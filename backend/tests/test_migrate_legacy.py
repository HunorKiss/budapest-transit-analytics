from datetime import UTC, date, datetime, timedelta

from sqlalchemy import DateTime, bindparam, create_engine, func, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.database import Base
from app.models import DelayEvent, Route
from app.services.sampling import SamplingPolicy
from scripts.migrate_legacy_delays import legacy_row_to_event, legacy_service_date, migrate

SETTINGS = Settings(_env_file=None, event_retention_days=30, sampling_rates="3:1.0")
TODAY = date(2026, 1, 20)
CUTOFF = TODAY - timedelta(days=30)
OBS = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
POLICY = SamplingPolicy({1: 1.0, 3: 1.0, 0: 0.0}, 1.0)


def _row(**overrides):
    row = {
        "trip_id": "t1",
        "route_id": "r1",
        "stop_id": "s1",
        "stop_sequence": 3,
        "delay_seconds": 90,
        "event_timestamp": OBS - timedelta(minutes=2),
        "scheduled_timestamp": None,
        "observed_at": OBS,
    }
    row.update(overrides)
    return row


def test_row_conversion_derives_service_date_and_flags():
    event = legacy_row_to_event(_row(), {"r1": 3}, POLICY, SETTINGS, CUTOFF)
    assert event["service_date"] == date(2026, 1, 10)
    assert event["occurred"] is True and event["vehicle_type"] == 3
    assert event["scheduled_timestamp"] == OBS - timedelta(minutes=2) - timedelta(seconds=90)
    assert (event["local_hour"], event["local_date"]) == (12, date(2026, 1, 10))


def test_post_midnight_event_belongs_to_previous_service_day():
    # 00:30 Budapest on Jan 11 (23:30 UTC Jan 10) is still service day Jan 10.
    ts = datetime(2026, 1, 10, 23, 30, tzinfo=UTC)
    assert legacy_service_date(ts) == date(2026, 1, 10)
    event = legacy_row_to_event(
        _row(event_timestamp=ts, observed_at=ts + timedelta(minutes=1)),
        {"r1": 3},
        POLICY,
        SETTINGS,
        CUTOFF,
    )
    assert event["service_date"] == date(2026, 1, 10)
    assert event["local_date"] == date(2026, 1, 11)


def test_row_skip_reasons():
    def reason(**kw):
        return legacy_row_to_event(_row(**kw), {"r1": 3, "r0": 0}, POLICY, SETTINGS, CUTOFF)

    assert reason(delay_seconds=None) == "null_delay"
    assert reason(trip_id=None) == "missing_key"
    assert reason(stop_sequence=None) == "missing_key"
    assert reason(event_timestamp=None) == "missing_key"
    assert reason(delay_seconds=99999) == "outlier"
    assert reason(delay_seconds=-5000) == "outlier"
    assert reason(event_timestamp=OBS + timedelta(minutes=5)) == "not_occurred"
    assert reason(route_id="r0") == "unsampled"
    old = datetime(2025, 11, 1, 12, tzinfo=UTC)
    assert reason(event_timestamp=old, observed_at=old) == "out_of_retention"


def _db() -> Session:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    db = Session(engine)
    db.execute(
        text(
            "CREATE TABLE delay_observations_legacy (id INTEGER PRIMARY KEY, trip_id TEXT, "
            "route_id TEXT, stop_id TEXT, stop_sequence INTEGER, delay_seconds INTEGER, "
            "event_timestamp DATETIME, scheduled_timestamp DATETIME, observed_at DATETIME, "
            "source TEXT)"
        )
    )
    db.add(Route(route_id="r1", route_type=3))
    db.commit()
    return db


def _insert(db, **overrides):
    row = _row(**overrides)
    stmt = text(
        "INSERT INTO delay_observations_legacy (trip_id, route_id, stop_id, stop_sequence, "
        "delay_seconds, event_timestamp, scheduled_timestamp, observed_at) VALUES "
        "(:trip_id, :route_id, :stop_id, :stop_sequence, :delay_seconds, :event_timestamp, "
        ":scheduled_timestamp, :observed_at)"
    ).bindparams(
        *[
            bindparam(name, type_=DateTime(timezone=True))
            for name in ("event_timestamp", "scheduled_timestamp", "observed_at")
        ]
    )
    db.execute(stmt, row)


def _fixture(db):
    _insert(db)  # good
    _insert(db, observed_at=OBS + timedelta(seconds=15), delay_seconds=120)  # duplicate, newer
    _insert(db, trip_id="t2", delay_seconds=None)
    _insert(db, trip_id="t3", delay_seconds=50000)
    _insert(db, trip_id="t4", event_timestamp=OBS + timedelta(minutes=9))  # prediction
    late = datetime(2026, 1, 10, 23, 30, tzinfo=UTC)
    _insert(db, trip_id="t5", event_timestamp=late, observed_at=late + timedelta(minutes=1))
    db.commit()


def _events(db):
    return {
        (e.trip_id, e.stop_sequence): e
        for e in db.scalars(select(DelayEvent).order_by(DelayEvent.trip_id))
    }


def test_migrate_deduplicates_counts_and_is_idempotent():
    db = _db()
    _fixture(db)
    report = migrate(db, window_minutes=60, settings=SETTINGS, today=TODAY)
    assert report["rows_read"] == 6
    assert report["kept"] == 3
    assert report["skipped"] == {"null_delay": 1, "outlier": 1, "not_occurred": 1}
    events = _events(db)
    assert set(events) == {("t1", 3), ("t5", 3)}
    assert events[("t1", 3)].delay_seconds == 120  # newest observation wins
    assert events[("t5", 3)].service_date == date(2026, 1, 10)
    assert report["events_written"] == 2
    before = {k: (e.delay_seconds, e.service_date) for k, e in events.items()}

    second = migrate(db, window_minutes=60, settings=SETTINGS, today=TODAY)
    assert second["kept"] == 3
    assert db.scalar(select(func.count()).select_from(DelayEvent)) == 2
    assert {k: (e.delay_seconds, e.service_date) for k, e in _events(db).items()} == before


def test_dry_run_writes_nothing_and_reports_counts():
    db = _db()
    _fixture(db)
    report = migrate(db, dry_run=True, settings=SETTINGS, today=TODAY)
    assert report["dry_run"] is True
    assert report["kept"] == 3 and report["events_written"] == 0
    assert db.scalar(select(func.count()).select_from(DelayEvent)) == 0


def test_since_until_limit_the_range_and_empty_table_is_fine():
    db = _db()
    _fixture(db)
    report = migrate(db, since=date(2026, 1, 11), settings=SETTINGS, today=TODAY)
    assert report["rows_read"] == 0
    report = migrate(db, until=date(2026, 1, 9), settings=SETTINGS, today=TODAY)
    assert report["rows_read"] == 0
    empty = _db()
    assert migrate(empty, settings=SETTINGS, today=TODAY)["rows_read"] == 0


def test_rerun_does_not_inflate_update_count():
    db = _db()
    _fixture(db)
    migrate(db, window_minutes=60, settings=SETTINGS, today=TODAY)
    migrate(db, window_minutes=60, settings=SETTINGS, today=TODAY)
    assert {e.update_count for e in _events(db).values()} == {1}
