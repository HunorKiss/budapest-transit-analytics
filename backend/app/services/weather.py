from datetime import UTC, date, datetime
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.core.config import get_settings

HOURLY_FIELDS = (
    "temperature_2m,apparent_temperature,precipitation,rain,snowfall,"
    "wind_speed_10m,wind_gusts_10m,relative_humidity_2m,cloud_cover,weather_code"
)


class WeatherClient:
    _current_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    async def current(self) -> dict[str, Any]:
        settings = get_settings()
        cache_key = f"{settings.budapest_latitude},{settings.budapest_longitude}"
        cached = self._current_cache.get(cache_key)
        if cached and monotonic() - cached[0] < settings.weather_cache_ttl_seconds:
            return cached[1]
        params = {
            "latitude": settings.budapest_latitude,
            "longitude": settings.budapest_longitude,
            "timezone": settings.timezone,
            "current": HOURLY_FIELDS,
            "hourly": HOURLY_FIELDS,
            "forecast_days": 1,
        }
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.get(settings.open_meteo_base_url, params=params)
            response.raise_for_status()
            payload = response.json()
            self._current_cache[cache_key] = (monotonic(), payload)
            return payload

    async def history(self, start_date: date, end_date: date) -> dict[str, Any]:
        settings = get_settings()
        params = {
            "latitude": settings.budapest_latitude,
            "longitude": settings.budapest_longitude,
            "timezone": settings.timezone,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "hourly": HOURLY_FIELDS,
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(settings.open_meteo_archive_url, params=params)
            response.raise_for_status()
            return response.json()


def normalize_hourly(payload: dict[str, Any]) -> list[dict[str, Any]]:
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    keys = {
        "temperature_c": "temperature_2m",
        "apparent_temperature_c": "apparent_temperature",
        "precipitation_mm": "precipitation",
        "rain_mm": "rain",
        "snowfall_cm": "snowfall",
        "wind_speed_kmh": "wind_speed_10m",
        "wind_gusts_kmh": "wind_gusts_10m",
        "humidity_pct": "relative_humidity_2m",
        "cloud_cover_pct": "cloud_cover",
        "weather_code": "weather_code",
    }
    normalized = []
    for index, raw_time in enumerate(times):
        timestamp = datetime.fromisoformat(raw_time)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=ZoneInfo("Europe/Budapest"))
        row: dict[str, Any] = {"observed_at": timestamp.astimezone(UTC)}
        for target, source in keys.items():
            values = hourly.get(source) or []
            row[target] = values[index] if index < len(values) else None
        normalized.append(row)
    return normalized


def weather_at(payload: dict[str, Any], timestamp: datetime) -> dict[str, Any] | None:
    rows = normalize_hourly(payload)
    if not rows:
        return None
    target = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=UTC)
    target = target.astimezone(UTC)
    nearest = min(rows, key=lambda row: abs((row["observed_at"] - target).total_seconds()))
    if abs((nearest["observed_at"] - target).total_seconds()) > 3600:
        return None
    return {key: value for key, value in nearest.items() if key != "observed_at"}
