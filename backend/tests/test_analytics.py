import itertools
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import DelayEvent, Route, VehiclePosition
from app.services.analytics import aggregate_delays, by_line, overview
from app.services.delay_store import local_fields, refresh_rollup


def _session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return Session(engine)


_counter = itertools.count()


def _add_delay(
    db, delay, when, route_id="r1", stop_id="s1", vehicle_type=None, occurred=True
):
    local_date, local_hour, local_weekday = local_fields(when)
    db.add(
        DelayEvent(
            service_date=local_date,
            trip_id=f"t{next(_counter)}",
            stop_sequence=1,
            route_id=route_id,
            stop_id=stop_id,
            vehicle_type=vehicle_type,
            delay_seconds=delay,
            event_timestamp=when,
            first_observed_at=when,
            last_observed_at=when,
            update_count=1,
            occurred=occurred,
            local_date=local_date,
            local_hour=local_hour,
            local_weekday=local_weekday,
        )
    )


def _commit(db):
    """Commit and rebuild the hourly rollup for every local date present."""
    db.commit()
    for day in db.scalars(select(DelayEvent.local_date).distinct()).all():
        refresh_rollup(db, day)


def test_aggregations_include_counts_and_median_and_local_hour():
    with _session() as db:
        db.add(Route(route_id="r1", route_type=3, short_name="1"))
        for delay in (10, 20, 500):
            _add_delay(db, delay, datetime(2026, 1, 5, 8, 0, tzinfo=UTC), vehicle_type=3)
        _commit(db)
        stop_rows = aggregate_delays(db, "stop_id", method="median")
        hour_rows = aggregate_delays(db, "hour", route_id="r1")
        date_rows = aggregate_delays(db, "date", route_id="r1")
        assert stop_rows[0]["median_delay_seconds"] == 20
        assert stop_rows[0]["sample_count"] == 3
        assert stop_rows[0]["value_seconds"] == 20
        # UTC 08:00 on 2026-01-05 is 09:00 Budapest (winter, UTC+1).
        assert hour_rows[0]["hour"] == 9
        assert date_rows[0]["date"] == "2026-01-05"
        assert date_rows[0]["sample_count"] == 3
        assert hour_rows[0]["delayed_percent"] == pytest.approx(100 / 3)
        assert aggregate_delays(db, "route_id", vehicle_type=3)[0]["sample_count"] == 3
        assert aggregate_delays(db, "route_id", vehicle_type=0) == []


def test_average_vs_median_value_and_on_time_percent_against_threshold():
    with _session() as db:
        # Default threshold is 60s: 10 and -30 are on_time, 500 is delayed, -500 is early.
        for delay in (10, -30, 500, -500):
            _add_delay(db, delay, datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
        _commit(db)
        avg_rows = aggregate_delays(db, "stop_id", method="average")
        med_rows = aggregate_delays(db, "stop_id", method="median")
        row = avg_rows[0]
        assert row["average_delay_seconds"] == pytest.approx((10 - 30 + 500 - 500) / 4)
        assert row["value_seconds"] == row["average_delay_seconds"]
        # median of sorted (-500, -30, 10, 500) = mean of two middle = -10.
        assert med_rows[0]["median_delay_seconds"] == pytest.approx(-10)
        assert med_rows[0]["value_seconds"] == pytest.approx(-10)
        # on_time: 10 and -30 -> 2/4; delayed: 500 -> 1/4 (early -500 is neither).
        assert row["on_time_percent"] == pytest.approx(50.0)
        assert row["delayed_percent"] == pytest.approx(25.0)
        assert row["max_delay_seconds"] == 500


def test_filters_narrow_the_result_set():
    with _session() as db:
        db.add(Route(route_id="tram", route_type=0, short_name="T"))
        db.add(Route(route_id="bus", route_type=3, short_name="B"))
        _add_delay(db, 100, datetime(2026, 1, 5, 8, 0, tzinfo=UTC), route_id="tram", stop_id="a",
                   vehicle_type=0)
        _add_delay(db, 200, datetime(2026, 1, 6, 9, 0, tzinfo=UTC), route_id="bus", stop_id="b",
                   vehicle_type=3)
        _commit(db)
        # route_id filter
        only_tram = aggregate_delays(db, "stop_id", route_id="tram")
        assert [r["stop_id"] for r in only_tram] == ["a"]
        # vehicle_type filter via the denormalized column
        only_bus = aggregate_delays(db, "route_id", vehicle_type=3)
        assert [r["route_id"] for r in only_bus] == ["bus"]
        # stop_id filter
        only_b = aggregate_delays(db, "route_id", stop_id="b")
        assert [r["route_id"] for r in only_b] == ["bus"]
        # date range (local-day bounds) keeps only 2026-01-05
        day_one = aggregate_delays(db, "date", start_date=None, end_date=None)
        assert {r["date"] for r in day_one} == {"2026-01-05", "2026-01-06"}
        ranged = aggregate_delays(
            db, "date", start_date=date(2026, 1, 5), end_date=date(2026, 1, 5)
        )
        assert {r["date"] for r in ranged} == {"2026-01-05"}


def test_hour_and_weekday_filters_use_budapest_local_time():
    with _session() as db:
        # UTC 23:00 on 2026-07-01 is 01:00 Budapest on 2026-07-02 (summer, UTC+2).
        _add_delay(db, 42, datetime(2026, 7, 1, 23, 0, tzinfo=UTC))
        _commit(db)
        # Budapest local hour is 1, not the UTC 23.
        assert aggregate_delays(db, "hour")[0]["hour"] == 1
        assert aggregate_delays(db, "stop_id", hour=1)[0]["sample_count"] == 1
        assert aggregate_delays(db, "stop_id", hour=23) == []
        # 2026-07-02 is a Thursday -> weekday 3.
        assert aggregate_delays(db, "stop_id", weekday=3)[0]["sample_count"] == 1
        assert aggregate_delays(db, "stop_id", weekday=2) == []


def test_by_line_groups_and_sorts_by_average_descending():
    with _session() as db:
        _add_delay(db, 100, datetime(2026, 1, 5, 8, 0, tzinfo=UTC), route_id="slow")
        _add_delay(db, 10, datetime(2026, 1, 5, 8, 0, tzinfo=UTC), route_id="fast")
        _add_delay(db, 20, datetime(2026, 1, 5, 8, 0, tzinfo=UTC), route_id="fast")
        _add_delay(db, 5, datetime(2026, 1, 5, 8, 0, tzinfo=UTC), route_id=None)
        _commit(db)
        rows = by_line(db)
        assert [r["route_id"] for r in rows] == ["slow", "fast", "unknown"]
        assert rows[0]["average_delay_seconds"] == 100
        assert rows[1]["average_delay_seconds"] == 15
        assert rows[1]["sample_count"] == 2


def test_overview_reports_delays_and_vehicle_freshness():
    with _session() as db:
        now = datetime.now(UTC)
        db.add(
            VehiclePosition(
                vehicle_id="v1",
                latitude=47.5,
                longitude=19.0,
                observed_at=now - timedelta(seconds=30),
                ingested_at=now,
            )
        )
        db.add(
            VehiclePosition(
                vehicle_id="v2",
                latitude=47.5,
                longitude=19.0,
                observed_at=now - timedelta(minutes=5),
                ingested_at=now,
            )
        )
        for delay in (10, 20, 500):
            _add_delay(db, delay, now)
        _add_delay(db, 9999, now + timedelta(hours=1), occurred=False)
        _commit(db)
        result = overview(db)
        assert result["tracked_vehicles"] == 1  # only v1 is fresh within 2 minutes
        assert result["observations"] == 3  # prediction (not occurred) excluded
        assert result["average_delay_seconds"] == pytest.approx((10 + 20 + 500) / 3)
        assert result["median_delay_seconds"] == 20
        assert result["delayed_percent"] == pytest.approx(100 / 3)
        assert result["realtime_stale"] is False


def test_overview_is_empty_without_observations():
    with _session() as db:
        result = overview(db)
        assert result["tracked_vehicles"] == 0
        assert result["observations"] == 0
        assert result["average_delay_seconds"] is None
        assert result["median_delay_seconds"] is None
        assert result["delayed_percent"] is None
        assert result["realtime_stale"] is True


def test_rollup_path_equals_event_path_for_average():
    with _session() as db:
        base = datetime(2026, 1, 5, 7, 0, tzinfo=UTC)
        for i, delay in enumerate((10, -30, 500, 90, 61, -500, 20, 45)):
            _add_delay(
                db,
                delay,
                base + timedelta(hours=i % 3, days=i % 2),
                route_id=f"r{i % 2}",
                vehicle_type=3,
            )
        _commit(db)
        for dimension in ("route_id", "hour", "date"):
            rollup = aggregate_delays(db, dimension, method="average")
            # A stop_id filter forces the event path; every event has stop s1.
            events = aggregate_delays(db, dimension, stop_id="s1", method="average")
            assert len(rollup) == len(events) > 0
            for fast, exact in zip(rollup, events, strict=True):
                assert fast[dimension] == exact[dimension]
                assert fast["sample_count"] == exact["sample_count"]
                assert fast["max_delay_seconds"] == exact["max_delay_seconds"]
                for key in ("average_delay_seconds", "on_time_percent", "delayed_percent"):
                    assert fast[key] == pytest.approx(exact[key])


def test_median_uses_events_not_rollup():
    with _session() as db:
        for delay in (10, 20, 500):
            _add_delay(db, delay, datetime(2026, 1, 5, 8, 0, tzinfo=UTC))
        db.commit()  # no rollup built: a rollup-based answer would be empty
        assert aggregate_delays(db, "hour", method="median")[0]["median_delay_seconds"] == 20
        assert aggregate_delays(db, "hour", method="average") == []


def test_prediction_rows_are_ignored():
    with _session() as db:
        _add_delay(db, 100, datetime(2026, 1, 5, 8, 0, tzinfo=UTC))
        _add_delay(db, 9000, datetime(2026, 1, 5, 8, 0, tzinfo=UTC), occurred=False)
        _commit(db)
        for method in ("average", "median"):
            rows = aggregate_delays(db, "stop_id", method=method)
            assert rows[0]["sample_count"] == 1
            assert rows[0]["max_delay_seconds"] == 100
        assert aggregate_delays(db, "route_id")[0]["max_delay_seconds"] == 100


def test_date_range_uses_local_calendar_days():
    with _session() as db:
        # 23:30 UTC on Jan 4 is 00:30 on Jan 5 in Budapest; 22:30 UTC Jan 5 is 23:30 Jan 5.
        _add_delay(db, 1, datetime(2026, 1, 4, 22, 59, tzinfo=UTC))  # local Jan 4 23:59
        _add_delay(db, 2, datetime(2026, 1, 4, 23, 30, tzinfo=UTC))  # local Jan 5 00:30
        _add_delay(db, 3, datetime(2026, 1, 5, 22, 30, tzinfo=UTC))  # local Jan 5 23:30
        _add_delay(db, 4, datetime(2026, 1, 5, 23, 0, tzinfo=UTC))  # local Jan 6 00:00
        _commit(db)
        for method, stop in (("average", None), ("median", None), ("average", "s1")):
            rows = aggregate_delays(
                db,
                "date",
                start_date=date(2026, 1, 5),
                end_date=date(2026, 1, 5),
                stop_id=stop,
                method=method,
            )
            assert [(r["date"], r["sample_count"]) for r in rows] == [("2026-01-05", 2)]
