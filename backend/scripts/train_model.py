from collections.abc import Iterator
from datetime import UTC

from sqlalchemy import select

from app.core.config import get_settings
from app.database import SessionLocal
from app.ml import train_rows
from app.models import DelayObservation, Route, WeatherObservation

# Number of DelayObservation rows pulled from the database per round trip. The
# ORM result set is streamed in chunks (yield_per) instead of materializing
# every row at once, so peak memory stays bounded on large datasets.
FETCH_CHUNK_SIZE = 5000


def _weather_by_hour(db) -> dict:
    weather_by_time = {}
    for weather_row in db.scalars(select(WeatherObservation)).all():
        weather_time = weather_row.observed_at
        if weather_time.tzinfo is None:
            weather_time = weather_time.replace(tzinfo=UTC)
        weather_by_time[weather_time] = weather_row
    return weather_by_time


def _iter_rows(db, route_types: dict, weather_by_time: dict) -> Iterator[dict]:
    # Stream delay observations in chronological order and build one lightweight
    # feature-source dict per row on demand. The ORM objects for each chunk are
    # released before the next chunk is fetched, keeping memory bounded.
    statement = (
        select(DelayObservation)
        .where(DelayObservation.delay_seconds.is_not(None))
        .order_by(DelayObservation.observed_at)
        .execution_options(yield_per=FETCH_CHUNK_SIZE)
    )
    for record in db.scalars(statement):
        observed_at = record.observed_at
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=UTC)
        row = {
            "route_id": record.route_id,
            "stop_id": record.stop_id,
            "stop_sequence": record.stop_sequence,
            "delay_seconds": record.delay_seconds,
            "observed_at": observed_at,
            "vehicle_type": route_types.get(record.route_id),
        }
        weather_hour = observed_at.replace(minute=0, second=0, microsecond=0)
        wx = weather_by_time.get(weather_hour)
        if wx:
            row["weather"] = {
                "temperature_c": wx.temperature_c,
                "apparent_temperature_c": wx.apparent_temperature_c,
                "precipitation_mm": wx.precipitation_mm,
                "rain_mm": wx.rain_mm,
                "snowfall_cm": wx.snowfall_cm,
                "wind_speed_kmh": wx.wind_speed_kmh,
                "wind_gusts_kmh": wx.wind_gusts_kmh,
                "humidity_pct": wx.humidity_pct,
                "cloud_cover_pct": wx.cloud_cover_pct,
                "weather_code": wx.weather_code,
            }
        yield row


def main():
    with SessionLocal() as db:
        route_types = {
            route.route_id: route.route_type for route in db.scalars(select(Route)).all()
        }
        weather_by_time = _weather_by_hour(db)
        print(train_rows(_iter_rows(db, route_types, weather_by_time), get_settings().model_path))


if __name__ == "__main__":
    main()
