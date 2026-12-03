import argparse
import asyncio
from datetime import date

from sqlalchemy import select

from app.core.config import get_settings
from app.database import SessionLocal
from app.models import WeatherObservation
from app.services.weather import WeatherClient, normalize_hourly


async def import_range(start_date: date, end_date: date) -> int:
    if end_date < start_date:
        raise ValueError("end date must not precede start date")
    if (end_date - start_date).days > 31:
        raise ValueError("Import at most 32 days per invocation")
    payload = await WeatherClient().history(start_date, end_date)
    rows = normalize_hourly(payload)
    settings = get_settings()
    location_key = f"{settings.budapest_latitude:.4f},{settings.budapest_longitude:.4f}"
    fields = (
        "temperature_c",
        "apparent_temperature_c",
        "precipitation_mm",
        "rain_mm",
        "snowfall_cm",
        "wind_speed_kmh",
        "wind_gusts_kmh",
        "humidity_pct",
        "cloud_cover_pct",
        "weather_code",
    )
    count = 0
    with SessionLocal() as db:
        for row in rows:
            existing = db.scalar(
                select(WeatherObservation).where(
                    WeatherObservation.location_key == location_key,
                    WeatherObservation.observed_at == row["observed_at"],
                )
            )
            values = {field: row[field] for field in fields}
            if existing:
                for field, value in values.items():
                    setattr(existing, field, value)
            else:
                db.add(
                    WeatherObservation(
                        location_key=location_key,
                        observed_at=row["observed_at"],
                        **values,
                    )
                )
            count += 1
        db.commit()
    return count


def main():
    parser = argparse.ArgumentParser(description="Import historical hourly Open-Meteo observations")
    parser.add_argument("start_date", type=date.fromisoformat)
    parser.add_argument("end_date", type=date.fromisoformat)
    args = parser.parse_args()
    count = asyncio.run(import_range(args.start_date, args.end_date))
    print(f"Stored {count} hourly weather records for {args.start_date} through {args.end_date}.")


if __name__ == "__main__":
    main()
