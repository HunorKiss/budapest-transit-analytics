import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest
from google.transit import gtfs_realtime_pb2
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import ingestion
from app.core.config import Settings
from app.database import Base
from app.models import (
    DelayEvent,
    DelayRollup,
    IngestionRun,
    Route,
    VehiclePosition,
    WeatherObservation,
)
from app.services import delay_store
from app.services.delay_store import local_fields
from app.services.sampling import trip_fraction

KEY = "SECRET-BKK-KEY-123"
NOW = datetime.now(UTC).replace(microsecond=0)


def _trip_with_fraction(prefix: str, keep: bool, rate: float = 0.15) -> str:
    for i in range(10_000):
        trip_id = f"{prefix}{i}"
        if (trip_fraction(trip_id) < rate) is keep:
            return trip_id
    raise AssertionError("no trip id found")


KEPT_BUS = _trip_with_fraction("bus-kept-", True)
DROPPED_BUS = _trip_with_fraction("bus-dropped-", False)


class FakeClient:
    def __init__(self, trip_updates=None, vehicles=None, error=None):
        self.trip_updates = trip_updates or gtfs_realtime_pb2.FeedMessage()
        self.vehicles = vehicles or gtfs_realtime_pb2.FeedMessage()
        self.error = error
        self.fetched = []

    async def fetch(self, feed):
        self.fetched.append(feed)
        if self.error:
            raise self.error
        return self.vehicles if feed == "VehiclePositions.pb" else self.trip_updates


def _service_date() -> str:
    return local_fields(NOW)[0].strftime("%Y%m%d")


def _trip_update(
    feed, trip_id, route_id, delay=90, stop_sequence=3, event_time=NOW - timedelta(seconds=60)
):
    entity = feed.entity.add(id=f"{trip_id}-{stop_sequence}")
    update = entity.trip_update
    update.trip.trip_id = trip_id
    update.trip.route_id = route_id
    update.trip.start_date = _service_date()
    update.timestamp = int(NOW.timestamp())
    stop = update.stop_time_update.add(stop_id="s1", stop_sequence=stop_sequence)
    if delay is not None:
        stop.arrival.delay = delay
    if event_time is not None:
        stop.arrival.time = int(event_time.timestamp())
    return update


def _vehicle_feed(vehicle_id="v1"):
    feed = gtfs_realtime_pb2.FeedMessage()
    vehicle = feed.entity.add(id=vehicle_id).vehicle
    vehicle.vehicle.id = vehicle_id
    vehicle.trip.trip_id = "t1"
    vehicle.position.latitude = 47.5
    vehicle.position.longitude = 19.1
    vehicle.timestamp = int(NOW.timestamp())
    return feed


@pytest.fixture
def factory(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(ingestion, "SessionLocal", session_factory)
    monkeypatch.setattr(ingestion, "engine", engine)
    monkeypatch.setattr(ingestion, "get_settings", lambda: Settings(_env_file=None))
    with session_factory() as db:
        db.add_all([Route(route_id="metro", route_type=1), Route(route_id="bus", route_type=3)])
        db.commit()
    return session_factory


def _events(factory) -> list[DelayEvent]:
    with factory() as db:
        return list(db.scalars(select(DelayEvent).order_by(DelayEvent.trip_id)))


def test_collect_twice_writes_one_row_per_sampled_event(factory):
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "metro-1", "metro")
    _trip_update(feed, KEPT_BUS, "bus")
    _trip_update(feed, DROPPED_BUS, "bus")
    _trip_update(feed, "metro-nodelay", "metro", delay=None, event_time=None)
    client = FakeClient(trip_updates=feed)

    first = asyncio.run(ingestion.collect_once(client))
    second = asyncio.run(ingestion.collect_once(client))

    assert first["delays"] == 2
    assert second["delays"] == 2
    rows = _events(factory)
    assert sorted(row.trip_id for row in rows) == sorted(["metro-1", KEPT_BUS])
    assert all(row.update_count == 2 for row in rows)
    metro = next(row for row in rows if row.trip_id == "metro-1")
    assert metro.vehicle_type == 1
    assert metro.delay_seconds == 90
    assert metro.occurred is True
    with factory() as db:
        runs = db.scalars(select(IngestionRun).where(IngestionRun.source == "TripUpdates.pb")).all()
        assert [run.records_count for run in runs] == [2, 2]
        assert all(run.status == "success" for run in runs)


def test_unsampled_trips_write_nothing_and_skip_schedule_lookup(factory, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("schedule lookup for an unsampled row")

    monkeypatch.setattr(delay_store, "scheduled_stop_timestamp", forbidden)
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, DROPPED_BUS, "bus", delay=None)
    counts = asyncio.run(ingestion.collect_once(FakeClient(trip_updates=feed)))
    assert counts["delays"] == 0
    assert _events(factory) == []


def test_null_delay_after_schedule_fallback_is_skipped_not_zero(factory, monkeypatch):
    calls = []
    monkeypatch.setattr(
        delay_store, "scheduled_stop_timestamp", lambda *a, **k: calls.append(a) or None
    )
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "metro-1", "metro", delay=None)
    asyncio.run(ingestion.collect_once(FakeClient(trip_updates=feed)))
    assert len(calls) == 1
    assert _events(factory) == []


def test_outliers_and_unkeyable_rows_are_not_stored(factory):
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "metro-1", "metro", delay=99999)
    _trip_update(feed, "metro-2", "metro", delay=-5000)
    update = _trip_update(feed, "metro-3", "metro")
    update.trip.start_date = ""
    asyncio.run(ingestion.collect_once(FakeClient(trip_updates=feed)))
    assert _events(factory) == []


def test_daily_cell_cap_limits_new_events_but_not_stored_events(factory, monkeypatch):
    monkeypatch.setattr(
        ingestion, "get_settings", lambda: Settings(_env_file=None, sampling_cell_daily_cap=1)
    )
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "metro-1", "metro")
    _trip_update(feed, "metro-2", "metro")
    asyncio.run(ingestion.collect_once(FakeClient(trip_updates=feed)))
    stored = [row.trip_id for row in _events(factory)]
    assert len(stored) == 1
    # A stored event keeps updating at the cap; a new stop of the same trip is a new event.
    more = gtfs_realtime_pb2.FeedMessage()
    _trip_update(more, stored[0], "metro")
    _trip_update(more, stored[0], "metro", stop_sequence=4)
    asyncio.run(ingestion.collect_once(FakeClient(trip_updates=more)))
    assert len(_events(factory)) == 1


def test_failing_fetch_never_exposes_the_bkk_key(factory, caplog):
    error = RuntimeError(f"GET https://example.test/TripUpdates.pb?key={KEY} failed")
    with caplog.at_level(logging.DEBUG):
        asyncio.run(ingestion.collect_once(FakeClient(error=error)))
    assert KEY not in caplog.text
    with factory() as db:
        runs = db.scalars(select(IngestionRun)).all()
        assert [run.status for run in runs] == ["failed", "failed"]
        assert {run.error_summary for run in runs} == {"RuntimeError"}


def test_vehicle_positions_are_idempotent(factory):
    client = FakeClient(vehicles=_vehicle_feed())
    first = asyncio.run(ingestion.collect_once(client))
    second = asyncio.run(ingestion.collect_once(client))
    assert (first["vehicles"], second["vehicles"]) == (1, 0)
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(VehiclePosition)) == 1


def test_positions_only_collector_never_downloads_trip_updates(factory, monkeypatch):
    settings = Settings(_env_file=None, collect_feeds="VehiclePositions.pb")
    monkeypatch.setattr(ingestion, "get_settings", lambda: settings)
    feed = gtfs_realtime_pb2.FeedMessage()
    _trip_update(feed, "metro-1", "metro")
    client = FakeClient(trip_updates=feed, vehicles=_vehicle_feed())

    counts = asyncio.run(ingestion.collect_once(client))

    assert client.fetched == ["VehiclePositions.pb"]
    assert counts == {"vehicles": 1, "delays": 0}
    assert _events(factory) == []
    with factory() as db:
        assert [run.source for run in db.scalars(select(IngestionRun))] == ["VehiclePositions.pb"]


def test_housekeeping_prunes_positions_marks_occurred_and_refreshes_rollup(factory):
    with factory() as db:
        for vehicle_id, age in (("old", timedelta(hours=3)), ("fresh", timedelta(minutes=1))):
            db.add(
                VehiclePosition(
                    vehicle_id=vehicle_id,
                    latitude=47.5,
                    longitude=19.0,
                    observed_at=NOW - age,
                    ingested_at=NOW,
                )
            )
        db.commit()
    feed = gtfs_realtime_pb2.FeedMessage()
    # Future stop time: stored as a prediction, then swept once the grace period has passed.
    _trip_update(feed, "metro-1", "metro", event_time=NOW + timedelta(minutes=2))
    asyncio.run(ingestion.collect_once(FakeClient(trip_updates=feed)))
    assert _events(factory)[0].occurred is False

    counts = ingestion.run_housekeeping(NOW + timedelta(minutes=2, seconds=301))

    assert counts["vehicles"] == 1
    assert counts["occurred"] == 1
    assert counts["rollup_rows"] == 1
    with factory() as db:
        assert db.scalars(select(VehiclePosition.vehicle_id)).all() == ["fresh"]
        assert db.scalar(select(func.count()).select_from(DelayRollup)) == 1


def test_cleanup_history_applies_retention(factory):
    settings = Settings(_env_file=None)
    with factory() as db:
        db.add(
            WeatherObservation(
                location_key="bp", observed_at=NOW - timedelta(days=settings.retention_days + 1)
            )
        )
        db.add(WeatherObservation(location_key="bp", observed_at=NOW))
        db.commit()
    counts = ingestion.cleanup_history()
    assert set(counts) == {"delays", "rollups", "weather"}
    assert counts["weather"] == 1


def test_run_collector_waits_for_missing_schema(monkeypatch):
    class Stop(Exception):
        pass

    sleeps = []
    ready = iter([False, True])

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise Stop

    async def fake_collect(client=None):
        return {}

    monkeypatch.setattr(ingestion, "_schema_ready", lambda: next(ready))
    monkeypatch.setattr(ingestion.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(ingestion, "collect_once", fake_collect)
    monkeypatch.setattr(ingestion, "run_housekeeping", lambda: {})
    monkeypatch.setattr(ingestion, "cleanup_history", lambda: {})
    monkeypatch.setattr(ingestion, "get_settings", lambda: Settings(_env_file=None))
    with pytest.raises(Stop):
        asyncio.run(ingestion.run_collector())
    assert sleeps[0] == ingestion.SCHEMA_RETRY_SECONDS
    assert sleeps[1] == 15


def test_schema_ready_detects_missing_tables(monkeypatch):
    empty = create_engine("sqlite://")
    monkeypatch.setattr(ingestion, "engine", empty)
    assert ingestion._schema_ready() is False
    Base.metadata.create_all(empty)
    assert ingestion._schema_ready() is True
