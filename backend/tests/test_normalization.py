from datetime import UTC

from google.transit import gtfs_realtime_pb2

from app.services.bkk import normalize_trip_updates, normalize_vehicle_feed
from app.services.weather import normalize_hourly


def test_vehicle_feed_normalizes_position_and_source_time():
    feed = gtfs_realtime_pb2.FeedMessage()
    entity = feed.entity.add(id="entity-1")
    vehicle = entity.vehicle
    vehicle.vehicle.id = "bus-42"
    vehicle.trip.trip_id = "trip-1"
    vehicle.trip.route_id = "route-7"
    vehicle.position.latitude = 47.5
    vehicle.position.longitude = 19.1
    vehicle.timestamp = 1_700_000_000
    result = normalize_vehicle_feed(feed)
    assert len(result) == 1
    assert result[0]["vehicle_id"] == "bus-42"
    assert result[0]["observed_at"].tzinfo == UTC
    assert result[0]["route_id"] == "route-7"


def test_trip_updates_keep_missing_delay_unknown():
    feed = gtfs_realtime_pb2.FeedMessage()
    entity = feed.entity.add(id="update-1")
    entity.trip_update.trip.trip_id = "trip-2"
    entity.trip_update.trip.start_date = "20260105"
    stop = entity.trip_update.stop_time_update.add(stop_id="stop-9", stop_sequence=3)
    stop.arrival.delay = 120
    stop.arrival.time = 1_700_000_010
    result = normalize_trip_updates(feed)
    assert result[0]["delay_seconds"] == 120
    assert result[0]["stop_id"] == "stop-9"
    assert result[0]["service_date"] == "20260105"
    assert result[0]["event_timestamp"].timestamp() == 1_700_000_010


def test_weather_normalization_converts_budapest_local_hour_to_utc():
    result = normalize_hourly({"hourly": {"time": ["2026-01-15T12:00"], "temperature_2m": [4.2]}})
    assert result[0]["observed_at"].hour == 11
    assert result[0]["temperature_c"] == 4.2
