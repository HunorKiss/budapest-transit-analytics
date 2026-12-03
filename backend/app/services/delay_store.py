"""Storage of delay events: upserts, partitions, occurred sweep, rollups and pruning.

Pure helpers (no database) are kept apart from the DB helpers so they test without
PostgreSQL. Partition DDL only runs on PostgreSQL; SQLite (tests, local dev) has a
single plain table.
"""

import re
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Date, bindparam, delete, func, select, text, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import DelayEvent, Route, VehiclePosition
from app.services.delay import calculate_delay
from app.services.gtfs import scheduled_stop_timestamp

LOCAL_TZ = ZoneInfo("Europe/Budapest")
PARTITION_PREFIX = "delay_events_p"
_PARTITION_RE = re.compile(rf"^{PARTITION_PREFIX}(\d{{4}})(\d{{2}})(\d{{2}})$")

SKIP_MISSING_KEY = "missing_key"
SKIP_NULL_DELAY = "null_delay"
SKIP_OUTLIER = "outlier"

_UPDATE_COLUMNS = (
    "route_id",
    "stop_id",
    "vehicle_type",
    "delay_seconds",
    "event_timestamp",
    "scheduled_timestamp",
    "last_observed_at",
    "local_date",
    "local_hour",
    "local_weekday",
)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def local_fields(ts: datetime) -> tuple[date, int, int]:
    """Budapest-local (date, hour, weekday with Monday=0) of a timestamp."""
    local = _aware(ts).astimezone(LOCAL_TZ)
    return local.date(), local.hour, local.weekday()


def build_event(
    item: dict[str, Any],
    vehicle_type: int | None,
    observed_at: datetime,
    settings: Settings,
    db: Session,
    gate: Callable[[date, date, int], str | None] | None = None,
) -> dict[str, Any] | str:
    """Turn one normalized TripUpdate stop row into an event dict, or return a skip reason.

    gate(service_date, local_date, local_hour) may return a skip reason (partition window,
    quota). It runs before the schedule lookup whenever the feed delay is present.

    The GTFS schedule lookup only runs when the feed gave no delay but an event time.
    Missing delay stays unknown (skipped); out-of-range delays are dropped, not clamped.
    """
    trip_id = item.get("trip_id")
    stop_sequence = item.get("stop_sequence")
    raw_date = item.get("service_date")
    service_date: date | None = None
    if isinstance(raw_date, date) and not isinstance(raw_date, datetime):
        service_date = raw_date
    elif raw_date:
        try:
            service_date = datetime.strptime(str(raw_date), "%Y%m%d").date()
        except ValueError:
            service_date = None
    if not trip_id or stop_sequence is None or service_date is None:
        return SKIP_MISSING_KEY

    event_timestamp = item.get("event_timestamp")
    reported = item.get("delay_seconds")
    bucket_time = event_timestamp if event_timestamp is not None else observed_at
    local_date, local_hour, local_weekday = local_fields(bucket_time)
    gated = False
    if reported is not None:
        if not settings.delay_min_seconds <= reported <= settings.delay_max_seconds:
            return SKIP_OUTLIER
        if gate is not None:
            gated = True
            reason = gate(service_date, local_date, local_hour)
            if reason:
                return reason
    scheduled = None
    if reported is None and event_timestamp is not None:
        scheduled = scheduled_stop_timestamp(
            db, trip_id, item.get("stop_id"), stop_sequence, service_date.strftime("%Y%m%d")
        )
    delay = calculate_delay(
        reported,
        int(event_timestamp.timestamp()) if event_timestamp else None,
        int(scheduled.timestamp()) if scheduled else None,
    )
    if delay is None:
        return SKIP_NULL_DELAY
    if delay < settings.delay_min_seconds or delay > settings.delay_max_seconds:
        return SKIP_OUTLIER
    if gate is not None and not gated:
        reason = gate(service_date, local_date, local_hour)
        if reason:
            return reason
    if scheduled is None and event_timestamp is not None:
        scheduled = event_timestamp - timedelta(seconds=delay)

    return {
        "service_date": service_date,
        "trip_id": trip_id,
        "stop_sequence": int(stop_sequence),
        "route_id": item.get("route_id"),
        "stop_id": item.get("stop_id"),
        "vehicle_type": vehicle_type,
        "delay_seconds": int(delay),
        "event_timestamp": event_timestamp,
        "scheduled_timestamp": scheduled,
        "first_observed_at": observed_at,
        "last_observed_at": observed_at,
        "update_count": 1,
        "occurred": event_timestamp is not None and _aware(event_timestamp) <= _aware(observed_at),
        "local_date": local_date,
        "local_hour": local_hour,
        "local_weekday": local_weekday,
    }


def _collapse(events: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per key (latest observation wins); PostgreSQL rejects repeated keys."""
    latest: dict[tuple, dict[str, Any]] = {}
    for event in events:
        key = (event["service_date"], event["trip_id"], event["stop_sequence"])
        current = latest.get(key)
        if current is None or _aware(event["last_observed_at"]) >= _aware(
            current["last_observed_at"]
        ):
            latest[key] = event
    return list(latest.values())


def upsert_events(
    db: Session,
    events: Iterable[dict[str, Any]],
    chunk_size: int = 2000,
    count_updates: bool = True,
) -> int:
    """Upsert events in chunks, committing per chunk. Returns the rows submitted.

    With count_updates=False an existing row keeps its update_count (used by the
    legacy migration so re-runs do not inflate it).

    Rows rejected by the out-of-order guard are included in the count because the
    database does not report them separately.
    """
    rows = list(events)
    if not rows:
        return 0
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgresql.insert
    elif dialect == "sqlite":
        insert = sqlite.insert
    else:
        raise NotImplementedError(f"Unsupported database dialect: {dialect}")
    table = DelayEvent.__table__
    written = 0
    for start in range(0, len(rows), chunk_size):
        chunk = _collapse(rows[start : start + chunk_size])
        stmt = insert(table).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=["service_date", "trip_id", "stop_sequence"],
            set_={
                **{name: stmt.excluded[name] for name in _UPDATE_COLUMNS},
                "update_count": table.c.update_count + 1 if count_updates else table.c.update_count,
                "occurred": table.c.occurred | stmt.excluded.occurred,
            },
            where=stmt.excluded.last_observed_at >= table.c.last_observed_at,
        )
        db.execute(stmt)
        db.commit()
        written += len(chunk)
    return written


# --- partitions -----------------------------------------------------------------------


def partition_name(day: date) -> str:
    return f"{PARTITION_PREFIX}{day:%Y%m%d}"


def partition_ddl(day: date) -> str:
    return (
        f"CREATE TABLE IF NOT EXISTS {partition_name(day)} PARTITION OF delay_events "
        f"FOR VALUES FROM ('{day.isoformat()}') TO ('{(day + timedelta(days=1)).isoformat()}')"
    )


def partition_window(today: date, settings: Settings) -> list[date]:
    """Days that get a partition: today-2 through today+PARTITION_AHEAD_DAYS."""
    return [
        today + timedelta(days=offset) for offset in range(-2, settings.partition_ahead_days + 1)
    ]


def ensure_partitions(db: Session, days: Iterable[date]) -> list[str]:
    """Create missing daily partitions. No-op unless PostgreSQL."""
    if db.get_bind().dialect.name != "postgresql":
        return []
    names = []
    for day in days:
        db.execute(text(partition_ddl(day)))
        names.append(partition_name(day))
    db.commit()
    return names


def partition_date(name: str) -> date | None:
    match = _PARTITION_RE.match(name)
    if not match:
        return None
    try:
        return date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def expired_partition_names(names: Iterable[str], today: date, retention_days: int) -> list[str]:
    """Partitions whose day is older than today - retention_days. Other names are ignored."""
    cutoff = today - timedelta(days=retention_days)
    expired = []
    for name in names:
        day = partition_date(name)
        if day is not None and day < cutoff:
            expired.append(name)
    return sorted(expired)


def list_partitions(db: Session) -> list[str]:
    rows = db.execute(
        text(
            "SELECT c.relname FROM pg_inherits i "
            "JOIN pg_class c ON c.oid = i.inhrelid "
            "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'delay_events'"
        )
    )
    return [row[0] for row in rows]


def drop_expired_partitions(db: Session, today: date, retention_days: int) -> int:
    """Drop expired partitions (PostgreSQL) or delete expired rows (SQLite).

    Returns the number of partitions dropped, or rows deleted on SQLite.
    """
    if db.get_bind().dialect.name == "postgresql":
        dropped = expired_partition_names(list_partitions(db), today, retention_days)
        for name in dropped:  # names are validated by _PARTITION_RE
            db.execute(text(f"DROP TABLE IF EXISTS {name}"))
        db.commit()
        return len(dropped)
    cutoff = today - timedelta(days=retention_days)
    result = db.execute(delete(DelayEvent).where(DelayEvent.service_date < cutoff))
    db.commit()
    return result.rowcount or 0


# --- occurred sweep, rollups, pruning -------------------------------------------------


def mark_occurred(db: Session, now: datetime, grace_seconds: int) -> int:
    """Mark events whose stop time is older than the grace period as occurred.

    The stored delay is then BKK's last reported value for the event.
    Only service dates >= today-2 are touched so partitions prune.
    """
    today = local_fields(now)[0]
    result = db.execute(
        update(DelayEvent)
        .where(
            DelayEvent.occurred.is_(False),
            DelayEvent.service_date >= today - timedelta(days=2),
            DelayEvent.event_timestamp <= now - timedelta(seconds=grace_seconds),
        )
        .values(occurred=True)
    )
    db.commit()
    return result.rowcount or 0


def refresh_rollup(db: Session, local_date: date, threshold_seconds: int | None = None) -> int:
    """Rebuild the hourly rollup rows of one local date from occurred events.

    Idempotent: deletes the date's rows, then re-inserts, in one transaction. Only call
    for dates whose events are still stored, or the date's rollup is emptied.
    """
    if threshold_seconds is None:
        from app.core.config import get_settings

        threshold_seconds = get_settings().delay_threshold_seconds
    median = (
        "percentile_cont(0.5) WITHIN GROUP (ORDER BY delay_seconds)"
        if db.get_bind().dialect.name == "postgresql"
        else "median(delay_seconds)"
    )
    params = {
        "d": local_date,
        "t": threshold_seconds,
        "lo": local_date - timedelta(days=2),
        "hi": local_date + timedelta(days=2),
    }
    try:
        db.execute(
            text("DELETE FROM delay_rollup_hourly WHERE local_date = :d").bindparams(
                bindparam("d", type_=Date)
            ),
            params,
        )
        insert_sql = text(
            "INSERT INTO delay_rollup_hourly (local_date, local_hour, route_id, vehicle_type, "
            "local_weekday, sample_count, delay_sum, delay_max, delay_min, on_time_count, "
            "delayed_count, median_seconds) "
            "SELECT local_date, local_hour, COALESCE(route_id, 'unknown'), "
            "COALESCE(vehicle_type, -1), MIN(local_weekday), COUNT(*), SUM(delay_seconds), "
            "MAX(delay_seconds), MIN(delay_seconds), "
            "SUM(CASE WHEN delay_seconds BETWEEN -:t AND :t THEN 1 ELSE 0 END), "
            f"SUM(CASE WHEN delay_seconds > :t THEN 1 ELSE 0 END), {median} "
            "FROM delay_events WHERE local_date = :d AND occurred "
            "AND service_date BETWEEN :lo AND :hi "
            "GROUP BY local_date, local_hour, COALESCE(route_id, 'unknown'), "
            "COALESCE(vehicle_type, -1)"
        ).bindparams(*(bindparam(name, type_=Date) for name in ("d", "lo", "hi")))
        result = db.execute(insert_sql, params)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result.rowcount or 0


def refresh_recent_rollups(db: Session, today_local: date, threshold_seconds: int | None = None):
    """Refresh the rollup for today-2..today, the days mark_occurred can still change."""
    return sum(
        refresh_rollup(db, today_local - timedelta(days=offset), threshold_seconds)
        for offset in (0, 1, 2)
    )


def prune_rollups(db: Session, retention_days: int, today_local: date | None = None) -> int:
    today_local = today_local or local_fields(datetime.now(UTC))[0]
    cutoff = today_local - timedelta(days=retention_days)
    result = db.execute(
        text("DELETE FROM delay_rollup_hourly WHERE local_date < :cutoff").bindparams(
            bindparam("cutoff", type_=Date)
        ),
        {"cutoff": cutoff},
    )
    db.commit()
    return result.rowcount or 0


def prune_vehicle_positions(db: Session, cutoff: datetime, batch_size: int = 50_000) -> int:
    """Delete positions older than cutoff in batches so no single delete is huge."""
    total = 0
    while True:
        ids = select(VehiclePosition.id).where(VehiclePosition.observed_at < cutoff)
        result = db.execute(
            delete(VehiclePosition).where(VehiclePosition.id.in_(ids.limit(batch_size)))
        )
        db.commit()
        deleted = result.rowcount or 0
        total += deleted
        if deleted < batch_size:
            return total


# --- collector state loaders ----------------------------------------------------------


def load_route_types(db: Session) -> dict[str, int | None]:
    return {row[0]: row[1] for row in db.execute(select(Route.route_id, Route.route_type))}


def load_cell_counts(db: Session, since_local_date: date) -> dict[tuple, int]:
    """Stored events per (local_date, vehicle_type, local_hour) cell, one grouped query."""
    rows = db.execute(
        select(
            DelayEvent.local_date,
            DelayEvent.vehicle_type,
            DelayEvent.local_hour,
            func.count(),
        )
        .where(DelayEvent.local_date >= since_local_date)
        .group_by(DelayEvent.local_date, DelayEvent.vehicle_type, DelayEvent.local_hour)
    )
    return {(row[0], row[1], row[2]): row[3] for row in rows}


def load_known_events(
    db: Session, since_service_date: date, trip_ids: Iterable[str], chunk_size: int = 500
) -> set[tuple]:
    """Keys (service_date, trip_id, stop_sequence) already stored for the given trips."""
    ids = sorted(set(trip_ids))
    known: set[tuple] = set()
    for start in range(0, len(ids), chunk_size):
        rows = db.execute(
            select(DelayEvent.service_date, DelayEvent.trip_id, DelayEvent.stop_sequence).where(
                DelayEvent.service_date >= since_service_date,
                DelayEvent.trip_id.in_(ids[start : start + chunk_size]),
            )
        )
        known.update((row[0], row[1], row[2]) for row in rows)
    return known
