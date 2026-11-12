import csv
import hashlib
import io
import os
import tempfile
import zipfile
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import CalendarException, CalendarService, Route, Stop, StopTime, Trip

# Rows per bulk insert batch. Keeps peak memory bounded for feeds with millions of
# stop_times rows (the full Budapest feed has ~6M) while staying efficient.
_BATCH_SIZE = 5_000
# Chunk size for streaming the download to disk and for the SHA-256 digest.
_DOWNLOAD_CHUNK_SIZE = 1 << 20


def _gtfs_time(value: str | None) -> int | None:
    if not value:
        return None
    parts = value.split(":")
    if len(parts) != 3:
        raise ValueError(f"Invalid GTFS time: {value}")
    hours, minutes, seconds = map(int, parts)
    if not 0 <= minutes < 60 or not 0 <= seconds < 60 or hours < 0:
        raise ValueError(f"Invalid GTFS time: {value}")
    return hours * 3600 + minutes * 60 + seconds


def _gtfs_date(value: str):
    return datetime.strptime(value, "%Y%m%d").date()


def scheduled_stop_timestamp(
    db: Session,
    trip_id: str,
    stop_id: str | None,
    stop_sequence: int | None,
    service_date: str | None,
):
    """Resolve schedule time only when GTFS trip, service day and stop are known."""
    if not service_date:
        return None
    try:
        day = _gtfs_date(service_date)
    except ValueError:
        return None
    trip = db.get(Trip, trip_id)
    if trip is None or not trip.service_id:
        return None
    exception = db.scalar(
        select(CalendarException.exception_type).where(
            CalendarException.service_id == trip.service_id,
            CalendarException.service_date == day,
        )
    )
    if exception == 2:
        return None
    if exception != 1:
        calendar = db.get(CalendarService, trip.service_id)
        if calendar is None or day < calendar.start_date or day > calendar.end_date:
            return None
        weekday_field = (
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        )[day.weekday()]
        if not getattr(calendar, weekday_field):
            return None
    query = select(StopTime).where(StopTime.trip_id == trip_id)
    if stop_sequence is not None:
        query = query.where(StopTime.stop_sequence == stop_sequence)
    elif stop_id:
        query = query.where(StopTime.stop_id == stop_id)
    else:
        return None
    scheduled = db.scalar(query.order_by(StopTime.stop_sequence).limit(1))
    if scheduled is None:
        return None
    seconds = scheduled.departure_seconds or scheduled.arrival_seconds
    if seconds is None:
        return None
    local_midnight = datetime.combine(day, time.min, tzinfo=ZoneInfo("Europe/Budapest"))
    return (local_midnight + timedelta(seconds=seconds)).astimezone(UTC)


def _rows(archive: zipfile.ZipFile, name: str) -> Iterator[dict[str, str]]:
    """Stream a CSV member row by row without materializing the whole table."""
    with archive.open(name) as raw:
        yield from csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig"))


def _bulk_insert(db: Session, model, mappings: Iterable[dict], batch_size: int) -> int:
    """Insert mappings in bounded batches and return the total number of rows written."""
    total = 0
    batch: list[dict] = []
    for mapping in mappings:
        batch.append(mapping)
        if len(batch) >= batch_size:
            db.bulk_insert_mappings(model, batch)
            total += len(batch)
            batch.clear()
    if batch:
        db.bulk_insert_mappings(model, batch)
        total += len(batch)
    return total


def _route_mappings(archive: zipfile.ZipFile) -> Iterator[dict]:
    for r in _rows(archive, "routes.txt"):
        yield {
            "route_id": r["route_id"],
            "short_name": r.get("route_short_name") or None,
            "long_name": r.get("route_long_name") or None,
            "route_type": int(r["route_type"]) if r.get("route_type") else None,
        }


def _stop_mappings(archive: zipfile.ZipFile) -> Iterator[dict]:
    for s in _rows(archive, "stops.txt"):
        yield {
            "stop_id": s["stop_id"],
            "name": s.get("stop_name") or None,
            "latitude": float(s["stop_lat"]) if s.get("stop_lat") else None,
            "longitude": float(s["stop_lon"]) if s.get("stop_lon") else None,
        }


def _trip_mappings(archive: zipfile.ZipFile) -> Iterator[dict]:
    for t in _rows(archive, "trips.txt"):
        yield {
            "trip_id": t["trip_id"],
            "route_id": t.get("route_id") or None,
            "service_id": t.get("service_id") or None,
            "headsign": t.get("trip_headsign") or None,
        }


def _stop_time_mappings(archive: zipfile.ZipFile) -> Iterator[dict]:
    for row in _rows(archive, "stop_times.txt"):
        yield {
            "trip_id": row["trip_id"],
            "stop_id": row["stop_id"],
            "stop_sequence": int(row["stop_sequence"]),
            "arrival_seconds": _gtfs_time(row.get("arrival_time")),
            "departure_seconds": _gtfs_time(row.get("departure_time")),
        }


def _calendar_mappings(archive: zipfile.ZipFile) -> Iterator[dict]:
    for row in _rows(archive, "calendar.txt"):
        yield {
            "service_id": row["service_id"],
            **{
                day: row.get(day) == "1"
                for day in (
                    "monday",
                    "tuesday",
                    "wednesday",
                    "thursday",
                    "friday",
                    "saturday",
                    "sunday",
                )
            },
            "start_date": _gtfs_date(row["start_date"]),
            "end_date": _gtfs_date(row["end_date"]),
        }


def _exception_mappings(archive: zipfile.ZipFile) -> Iterator[dict]:
    # calendar_dates may refer only to an existing calendar service per GTFS.
    for row in _rows(archive, "calendar_dates.txt"):
        yield {
            "service_id": row["service_id"],
            "service_date": _gtfs_date(row["date"]),
            "exception_type": int(row["exception_type"]),
        }


def _import_from_zip(zip_path: str, digest: str, db: Session) -> dict[str, int]:
    """Replace schedule entities transactionally, streaming each table in batches."""
    with zipfile.ZipFile(zip_path) as archive:
        names = set(archive.namelist())
        required = {"routes.txt", "stops.txt", "trips.txt", "stop_times.txt"}
        missing = required - names
        if missing:
            raise ValueError(
                f"GTFS archive is missing required files: {', '.join(sorted(missing))}"
            )
        has_calendar = "calendar.txt" in names
        has_exceptions = "calendar_dates.txt" in names

        # Replace in FK-safe order, atomically; IDs remain the provider's identifiers.
        db.execute(delete(StopTime))
        db.execute(delete(Trip))
        db.execute(delete(CalendarException))
        db.execute(delete(CalendarService))
        db.execute(delete(Stop))
        db.execute(delete(Route))

        routes = _bulk_insert(db, Route, _route_mappings(archive), _BATCH_SIZE)
        db.flush()
        stops = _bulk_insert(db, Stop, _stop_mappings(archive), _BATCH_SIZE)
        db.flush()
        trips = _bulk_insert(db, Trip, _trip_mappings(archive), _BATCH_SIZE)
        db.flush()
        stop_times = _bulk_insert(db, StopTime, _stop_time_mappings(archive), _BATCH_SIZE)
        calendar_services = (
            _bulk_insert(db, CalendarService, _calendar_mappings(archive), _BATCH_SIZE)
            if has_calendar
            else 0
        )
        db.flush()
        calendar_exceptions = (
            _bulk_insert(db, CalendarException, _exception_mappings(archive), _BATCH_SIZE)
            if has_exceptions
            else 0
        )
    db.commit()
    return {
        "routes": routes,
        "stops": stops,
        "trips": trips,
        "stop_times": stop_times,
        "calendar_services": calendar_services,
        "calendar_exceptions": calendar_exceptions,
        "sha256": digest,
    }


def import_gtfs_zip(content: bytes, db: Session) -> dict[str, int]:
    """Import an in-memory GTFS ZIP, streaming each table in bounded batches."""
    digest = hashlib.sha256(content).hexdigest()
    fd, zip_path = tempfile.mkstemp(suffix=".zip")
    try:
        with os.fdopen(fd, "wb") as destination:
            destination.write(content)
        return _import_from_zip(zip_path, digest, db)
    finally:
        os.unlink(zip_path)


async def download_and_import(url: str, db: Session) -> dict[str, int]:
    # Stream the compressed feed to a temp file so neither the download nor the
    # decompressed tables are ever fully held in memory at once.
    fd, zip_path = tempfile.mkstemp(suffix=".zip")
    try:
        hasher = hashlib.sha256()
        async with httpx.AsyncClient(timeout=90, follow_redirects=True) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                with os.fdopen(fd, "wb") as destination:
                    async for chunk in response.aiter_bytes(_DOWNLOAD_CHUNK_SIZE):
                        hasher.update(chunk)
                        destination.write(chunk)
        return _import_from_zip(zip_path, hasher.hexdigest(), db)
    finally:
        os.unlink(zip_path)
