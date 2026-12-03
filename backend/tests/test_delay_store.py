from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.database import Base
from app.models import DelayEvent, DelayRollup, VehiclePosition
from app.services import delay_store
from app.services.delay_store import (
    build_event,
    drop_expired_partitions,
    expired_partition_names,
    local_fields,
    mark_occurred,
    partition_ddl,
    partition_name,
    prune_rollups,
    prune_vehicle_positions,
    refresh_recent_rollups,
    refresh_rollup,
    upsert_events,
)

SETTINGS = Settings(_env_file=None)
T0 = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)


def _session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return Session(engine)


def _item(**overrides):
    item = {
        "trip_id": "t1",
        "route_id": "r1",
        "stop_id": "s1",
        "stop_sequence": 4,
        "delay_seconds": 90,
        "event_timestamp": T0 - timedelta(minutes=1),
        "service_date": "20260105",
        "observed_at": T0,
    }
    item.update(overrides)
    return item


def _event(db, observed_at=T0, vehicle_type=3, **overrides):
    result = build_event(_item(**overrides), vehicle_type, observed_at, SETTINGS, db)
    assert isinstance(result, dict), result
    return result


def _utc(value):
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def test_local_fields_use_budapest_time_across_dst():
    assert local_fields(datetime(2026, 1, 5, 23, 30, tzinfo=UTC)) == (date(2026, 1, 6), 0, 1)
    # 01:30 UTC on the spring-forward day is 03:30 local (hour 2 does not exist).
    assert local_fields(datetime(2026, 3, 29, 1, 30, tzinfo=UTC)) == (date(2026, 3, 29), 3, 6)
    assert local_fields(datetime(2026, 7, 1, 22, 30, tzinfo=UTC)) == (date(2026, 7, 2), 0, 3)


def test_build_event_fields_and_arithmetic_schedule():
    with _session() as db:
        event = _event(db)
    assert event["service_date"] == date(2026, 1, 5)
    assert event["scheduled_timestamp"] == T0 - timedelta(minutes=1, seconds=90)
    assert event["occurred"] is True
    assert (event["local_date"], event["local_hour"], event["local_weekday"]) == (
        date(2026, 1, 5),
        8,
        0,
    )
    assert event["first_observed_at"] == event["last_observed_at"] == T0


def test_future_event_is_not_occurred_and_buckets_by_event_time():
    with _session() as db:
        event = _event(db, event_timestamp=T0 + timedelta(hours=2))
    assert event["occurred"] is False
    assert event["local_hour"] == 11


def test_event_without_event_time_buckets_by_observation():
    with _session() as db:
        event = _event(db, event_timestamp=None)
    assert event["occurred"] is False
    assert event["scheduled_timestamp"] is None
    assert event["local_hour"] == 9


def test_null_delay_is_skipped_not_zero(monkeypatch):
    monkeypatch.setattr(delay_store, "scheduled_stop_timestamp", lambda *a, **k: None)
    with _session() as db:
        assert build_event(_item(delay_seconds=None), 3, T0, SETTINGS, db) == "null_delay"
        no_time = _item(delay_seconds=None, event_timestamp=None)
        assert build_event(no_time, 3, T0, SETTINGS, db) == "null_delay"


def test_schedule_lookup_only_when_delay_missing_and_event_time_known(monkeypatch):
    calls = []

    def fake_lookup(db, trip_id, stop_id, stop_sequence, service_date):
        calls.append((trip_id, stop_sequence, service_date))
        return T0 - timedelta(minutes=1, seconds=30)

    monkeypatch.setattr(delay_store, "scheduled_stop_timestamp", fake_lookup)
    with _session() as db:
        build_event(_item(), 3, T0, SETTINGS, db)
        assert calls == []
        event = build_event(_item(delay_seconds=None), 3, T0, SETTINGS, db)
        build_event(_item(delay_seconds=None, event_timestamp=None), 3, T0, SETTINGS, db)
    assert calls == [("t1", 4, "20260105")]
    assert event["delay_seconds"] == 30


@pytest.mark.parametrize("delay", [-1801, 7201, 100000])
def test_outliers_are_dropped_not_clamped(delay):
    with _session() as db:
        assert build_event(_item(delay_seconds=delay), 3, T0, SETTINGS, db) == "outlier"


@pytest.mark.parametrize("delay", [-1800, 7200])
def test_bounds_are_inclusive(delay):
    with _session() as db:
        assert isinstance(build_event(_item(delay_seconds=delay), 3, T0, SETTINGS, db), dict)


@pytest.mark.parametrize(
    "overrides",
    [
        {"service_date": None},
        {"service_date": "garbage"},
        {"stop_sequence": None},
        {"trip_id": None},
    ],
)
def test_unkeyable_rows_are_skipped(overrides):
    with _session() as db:
        assert build_event(_item(**overrides), 3, T0, SETTINGS, db) == "missing_key"


def test_upsert_twice_keeps_one_row_with_update_count_two():
    with _session() as db:
        upsert_events(db, [_event(db, T0, delay_seconds=60)])
        later = T0 + timedelta(seconds=15)
        upsert_events(db, [_event(db, later, delay_seconds=120)])
        rows = db.scalars(select(DelayEvent)).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.update_count == 2
        assert row.delay_seconds == 120
        assert _utc(row.first_observed_at) == T0
        assert _utc(row.last_observed_at) == later


def test_older_snapshot_does_not_overwrite_newer():
    with _session() as db:
        upsert_events(db, [_event(db, T0 + timedelta(seconds=30), delay_seconds=200)])
        upsert_events(db, [_event(db, T0, delay_seconds=10)])
        row = db.scalars(select(DelayEvent)).one()
        assert row.delay_seconds == 200
        assert row.update_count == 1
        assert _utc(row.last_observed_at) == T0 + timedelta(seconds=30)


def test_occurred_flag_latches():
    with _session() as db:
        upsert_events(db, [_event(db, T0)])
        assert db.scalars(select(DelayEvent.occurred)).one() is True
        # A later estimate moves the event into the future: it must stay occurred.
        future = _event(db, T0 + timedelta(seconds=15), event_timestamp=T0 + timedelta(hours=1))
        assert future["occurred"] is False
        upsert_events(db, [future])
        assert db.scalars(select(DelayEvent.occurred)).one() is True


def test_duplicate_keys_inside_one_chunk_collapse_to_latest():
    with _session() as db:
        events = [
            _event(db, T0 + timedelta(seconds=15), delay_seconds=70),
            _event(db, T0, delay_seconds=50),
        ]
        assert upsert_events(db, events, chunk_size=10) == 1
        row = db.scalars(select(DelayEvent)).one()
        assert row.delay_seconds == 70
        assert row.update_count == 1


def test_chunks_commit_separately():
    with _session() as db:
        events = [_event(db, trip_id=f"t{i}") for i in range(5)]
        assert upsert_events(db, events, chunk_size=2) == 5
        assert db.scalar(select(func.count()).select_from(DelayEvent)) == 5
        assert upsert_events(db, []) == 0


def _insert(db, **overrides):
    event = _event(db, **overrides)
    upsert_events(db, [event])
    return event


def test_mark_occurred_respects_grace_period():
    with _session() as db:
        event_time = T0 + timedelta(minutes=10)
        _insert(db, event_timestamp=event_time)
        assert mark_occurred(db, event_time + timedelta(seconds=299), 300) == 0
        assert db.scalars(select(DelayEvent.occurred)).one() is False
        assert mark_occurred(db, event_time + timedelta(seconds=300), 300) == 1
        assert db.scalars(select(DelayEvent.occurred)).one() is True


def test_mark_occurred_ignores_old_service_dates():
    with _session() as db:
        _insert(db, event_timestamp=T0 + timedelta(minutes=10), service_date="20260101")
        assert mark_occurred(db, T0 + timedelta(hours=1), 300) == 0


def test_partition_name_bounds_and_ddl():
    day = date(2026, 3, 9)
    assert partition_name(day) == "delay_events_p20260309"
    assert partition_ddl(day) == (
        "CREATE TABLE IF NOT EXISTS delay_events_p20260309 PARTITION OF delay_events "
        "FOR VALUES FROM ('2026-03-09') TO ('2026-03-10')"
    )
    assert "TO ('2027-01-01')" in partition_ddl(date(2026, 12, 31))


def test_partition_window():
    days = delay_store.partition_window(date(2026, 1, 5), Settings(_env_file=None))
    assert days[0] == date(2026, 1, 3)
    assert days[-1] == date(2026, 1, 8)


def test_expired_partition_names_boundary():
    today = date(2026, 2, 10)
    names = [
        "delay_events_p20260110",  # exactly 31 days old: expired
        "delay_events_p20260111",  # exactly 30 days old: kept
        "delay_events_p20260209",
        "delay_events_pbad",
        "other_table",
    ]
    assert expired_partition_names(names, today, 30) == ["delay_events_p20260110"]
    assert expired_partition_names([], today, 30) == []


def test_ensure_partitions_is_noop_on_sqlite():
    with _session() as db:
        assert delay_store.ensure_partitions(db, [date(2026, 1, 5)]) == []


def test_sqlite_retention_deletes_old_service_dates():
    with _session() as db:
        _insert(db, trip_id="old", service_date="20251201")
        _insert(db, trip_id="new", service_date="20260105")
        assert drop_expired_partitions(db, date(2026, 1, 5), 30) == 1
        assert db.scalars(select(DelayEvent.trip_id)).all() == ["new"]


def test_rollup_refresh_counts_and_idempotence():
    with _session() as db:
        for i, delay in enumerate((-100, 0, 60, 61, 300)):
            _insert(db, trip_id=f"t{i}", delay_seconds=delay)
        # Not occurred: predictions are ignored.
        _insert(db, trip_id="future", event_timestamp=T0 + timedelta(hours=1), delay_seconds=999)
        # Another route and hour.
        _insert(
            db,
            trip_id="other",
            route_id=None,
            delay_seconds=30,
            event_timestamp=T0 - timedelta(hours=2),
            vehicle_type=None,
        )
        for _ in range(2):
            assert refresh_rollup(db, date(2026, 1, 5), 60) == 2
        rows = {
            (r.local_hour, r.route_id, r.vehicle_type): r for r in db.scalars(select(DelayRollup))
        }
        cell = rows[(8, "r1", 3)]
        assert cell.sample_count == 5
        assert cell.delay_sum == 321
        assert (cell.delay_max, cell.delay_min) == (300, -100)
        assert cell.on_time_count == 2  # 0 and 60; -100 is early, 61 and 300 are delayed
        assert cell.delayed_count == 2
        assert cell.median_seconds == 60
        assert cell.local_weekday == 0
        other = rows[(7, "unknown", -1)]
        assert (other.sample_count, other.delay_sum) == (1, 30)


def test_rollup_local_hour_for_dst_day():
    with _session() as db:
        when = datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
        _insert(
            db,
            observed_at=when + timedelta(minutes=1),
            event_timestamp=when,
            service_date="20260329",
        )
        assert refresh_rollup(db, date(2026, 3, 29), 60) == 1
        assert db.scalars(select(DelayRollup.local_hour)).one() == 3


def test_refresh_recent_rollups_rebuilds_today_and_yesterday():
    with _session() as db:
        _insert(db, trip_id="a")
        _insert(
            db,
            trip_id="b",
            service_date="20260104",
            event_timestamp=T0 - timedelta(days=1),
            observed_at=T0 - timedelta(days=1) + timedelta(minutes=1),
        )
        assert refresh_recent_rollups(db, date(2026, 1, 5), 60) == 2
        assert db.scalar(select(func.count()).select_from(DelayRollup)) == 2


def test_prune_rollups():
    with _session() as db:
        _insert(db)
        refresh_rollup(db, date(2026, 1, 5), 60)
        assert prune_rollups(db, 365, date(2026, 1, 6)) == 0
        assert prune_rollups(db, 0, date(2026, 1, 6)) == 1


def test_prune_vehicle_positions_in_batches():
    with _session() as db:
        for i in range(7):
            db.add(
                VehiclePosition(
                    vehicle_id=f"v{i}",
                    latitude=47.5,
                    longitude=19.0,
                    observed_at=T0 - timedelta(hours=3, minutes=i),
                    ingested_at=T0,
                )
            )
        db.add(
            VehiclePosition(
                vehicle_id="fresh", latitude=47.5, longitude=19.0, observed_at=T0, ingested_at=T0
            )
        )
        db.commit()
        assert prune_vehicle_positions(db, T0 - timedelta(hours=2), batch_size=3) == 7
        assert db.scalars(select(VehiclePosition.vehicle_id)).all() == ["fresh"]


def test_state_loaders():
    with _session() as db:
        _insert(db, trip_id="t1", vehicle_type=3)
        _insert(db, trip_id="t2", vehicle_type=3, stop_sequence=5)
        assert delay_store.load_cell_counts(db, date(2026, 1, 5)) == {(date(2026, 1, 5), 3, 8): 2}
        assert delay_store.load_known_events(db, date(2026, 1, 5), ["t1", "t2", "t3"]) == {
            (date(2026, 1, 5), "t1", 4),
            (date(2026, 1, 5), "t2", 5),
        }


def test_postgresql_ddl_is_partitioned_with_composite_key():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex, CreateTable

    dialect = postgresql.dialect()
    ddl = str(CreateTable(DelayEvent.__table__).compile(dialect=dialect))
    assert "PARTITION BY RANGE (service_date)" in ddl
    assert "PRIMARY KEY (service_date, trip_id, stop_sequence)" in ddl
    indexes = {
        i.name: str(CreateIndex(i).compile(dialect=dialect)) for i in DelayEvent.__table__.indexes
    }
    assert "WHERE NOT occurred" in indexes["ix_delay_events_pending"]
    assert set(indexes) == {
        "ix_delay_events_local",
        "ix_delay_events_stop",
        "ix_delay_events_pending",
    }
