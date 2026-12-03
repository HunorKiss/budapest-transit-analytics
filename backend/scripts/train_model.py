from collections.abc import Iterator
from datetime import UTC

from sqlalchemy import select

from app.core.config import get_settings
from app.database import SessionLocal
from app.ml import train_rows
from app.models import WeatherObservation
from app.services.training_data import sample_training_rows


def _weather_by_hour(db) -> dict:
    weather_by_time = {}
    for weather_row in db.scalars(select(WeatherObservation)).all():
        weather_time = weather_row.observed_at
        if weather_time.tzinfo is None:
            weather_time = weather_time.replace(tzinfo=UTC)
        weather_by_time[weather_time] = weather_row
    return weather_by_time


def _iter_rows(rows: Iterator[dict], weather_by_time: dict) -> Iterator[dict]:
    # Attach the hourly weather to each sampled row; the sampler already provides
    # route, stop, delay, vehicle type and the UTC event time.
    for row in rows:
        observed_at = row["observed_at"]
        wx = weather_by_time.get(observed_at.replace(minute=0, second=0, microsecond=0))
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
        rows, summary = sample_training_rows(db, get_settings())
        weather_by_time = _weather_by_hour(db)
        print(
            "Training sample: "
            f"{summary['rows']} rows from {summary['cells']} cells "
            f"({summary['days']} days, vehicle types {summary['vehicle_types']}, "
            f"hours {summary['hours']}); {summary['available_rows']} usable events available"
        )
        print(train_rows(_iter_rows(rows, weather_by_time), get_settings().model_path))


if __name__ == "__main__":
    main()
