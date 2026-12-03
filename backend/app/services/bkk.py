from datetime import UTC, datetime
from typing import Any

import httpx
from google.transit import gtfs_realtime_pb2

from app.core.config import get_settings

FEEDS = ("VehiclePositions.pb", "TripUpdates.pb", "Alerts.pb")


class BkkClient:
    def __init__(self, api_key: str | None = None, base_url: str | None = None):
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.bkk_api_key
        self.base_url = (base_url or settings.bkk_base_url).rstrip("/")

    async def fetch(self, feed: str) -> gtfs_realtime_pb2.FeedMessage:
        if feed not in FEEDS:
            raise ValueError("Unsupported BKK feed")
        if not self.api_key:
            raise RuntimeError("BKK_API_KEY is not configured")
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(f"{self.base_url}/{feed}", params={"key": self.api_key})
            response.raise_for_status()
        if len(response.content) > 25_000_000:
            raise ValueError("BKK feed exceeded the 25 MB response limit")
        message = gtfs_realtime_pb2.FeedMessage()
        message.ParseFromString(response.content)
        return message


def normalize_vehicle_feed(message: Any) -> list[dict[str, Any]]:
    output = []
    now = datetime.now(UTC)
    for entity in message.entity:
        if not entity.HasField("vehicle"):
            continue
        item = entity.vehicle
        if not item.HasField("position"):
            continue
        timestamp = int(item.timestamp) if item.HasField("timestamp") else int(now.timestamp())
        trip = item.trip if item.HasField("trip") else None
        output.append(
            {
                "vehicle_id": item.vehicle.id or entity.id,
                "trip_id": trip.trip_id if trip and trip.trip_id else None,
                "route_id": trip.route_id if trip and trip.route_id else None,
                "latitude": item.position.latitude,
                "longitude": item.position.longitude,
                "bearing": item.position.bearing if item.position.HasField("bearing") else None,
                "speed": item.position.speed if item.position.HasField("speed") else None,
                "observed_at": datetime.fromtimestamp(timestamp, UTC),
            }
        )
    return output


def normalize_trip_updates(message: Any) -> list[dict[str, Any]]:
    output = []
    now = datetime.now(UTC)
    for entity in message.entity:
        if not entity.HasField("trip_update"):
            continue
        update = entity.trip_update
        trip = update.trip
        observed_at = datetime.fromtimestamp(
            int(update.timestamp) if update.HasField("timestamp") else int(now.timestamp()), UTC
        )
        for stop in update.stop_time_update:
            arrival = (
                stop.arrival.delay
                if stop.HasField("arrival") and stop.arrival.HasField("delay")
                else None
            )
            departure = (
                stop.departure.delay
                if stop.HasField("departure") and stop.departure.HasField("delay")
                else None
            )
            event_time = (
                stop.departure.time
                if stop.HasField("departure") and stop.departure.HasField("time")
                else stop.arrival.time
                if stop.HasField("arrival") and stop.arrival.HasField("time")
                else None
            )
            output.append(
                {
                    "trip_id": trip.trip_id or None,
                    "route_id": trip.route_id or None,
                    "stop_id": stop.stop_id or None,
                    "stop_sequence": stop.stop_sequence if stop.HasField("stop_sequence") else None,
                    "delay_seconds": departure if departure is not None else arrival,
                    "event_timestamp": datetime.fromtimestamp(event_time, UTC)
                    if event_time
                    else None,
                    "service_date": trip.start_date or None,
                    "observed_at": observed_at,
                }
            )
    return output
