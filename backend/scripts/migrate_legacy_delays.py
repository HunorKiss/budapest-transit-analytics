"""Copy usable rows of the legacy delay table into delay_events (resumable, idempotent).

Usage: python -m scripts.migrate_legacy_delays [--table delay_observations_legacy]
       [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--window-minutes 60] [--dry-run]

--since/--until are UTC dates (inclusive). The legacy table never stored a service date, so
it is derived as the Budapest-local date of (event_timestamp - 3 h). That shift assigns
post-midnight trips to the previous service day. It is an approximation for legacy rows only.
"""
import argparse
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.database import SessionLocal
from app.services.delay_store import (
    SKIP_MISSING_KEY,
    SKIP_NULL_DELAY,
    SKIP_OUTLIER,
    ensure_partitions,
    load_route_types,
    local_fields,
    upsert_events,
)
from app.services.sampling import SamplingPolicy

SKIP_NOT_OCCURRED = "not_occurred"
SKIP_UNSAMPLED = "unsampled"
SKIP_OUT_OF_RETENTION = "out_of_retention"
SERVICE_DAY_SHIFT = timedelta(hours=3)
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DT = DateTime(timezone=True)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def legacy_service_date(event_timestamp: datetime) -> date:
    local = _aware(event_timestamp).astimezone(ZoneInfo("Europe/Budapest"))
    return (local - SERVICE_DAY_SHIFT).date()


def legacy_row_to_event(
    row: dict[str, Any],
    route_types: dict[str, int | None],
    policy: SamplingPolicy,
    settings: Settings,
    retention_cutoff: date,
) -> dict[str, Any] | str:
    """Convert one legacy row to an event dict, or return the skip reason."""
    trip_id = row.get("trip_id")
    stop_sequence = row.get("stop_sequence")
    event_timestamp = row.get("event_timestamp")
    observed_at = row.get("observed_at")
    delay = row.get("delay_seconds")
    if delay is None:
        return SKIP_NULL_DELAY
    if not trip_id or stop_sequence is None or event_timestamp is None or observed_at is None:
        return SKIP_MISSING_KEY
    if delay < settings.delay_min_seconds or delay > settings.delay_max_seconds:
        return SKIP_OUTLIER
    event_timestamp, observed_at = _aware(event_timestamp), _aware(observed_at)
    if event_timestamp > observed_at:
        return SKIP_NOT_OCCURRED
    vehicle_type = route_types.get(row.get("route_id"))
    if not policy.keeps(trip_id, vehicle_type):
        return SKIP_UNSAMPLED
    service_date = legacy_service_date(event_timestamp)
    if service_date < retention_cutoff:
        return SKIP_OUT_OF_RETENTION
    scheduled = row.get("scheduled_timestamp")
    if scheduled is None:
        scheduled = event_timestamp - timedelta(seconds=int(delay))
    local_date, local_hour, local_weekday = local_fields(event_timestamp)
    return {
        "service_date": service_date,
        "trip_id": trip_id,
        "stop_sequence": int(stop_sequence),
        "route_id": row.get("route_id"),
        "stop_id": row.get("stop_id"),
        "vehicle_type": vehicle_type,
        "delay_seconds": int(delay),
        "event_timestamp": event_timestamp,
        "scheduled_timestamp": _aware(scheduled),
        "first_observed_at": observed_at,
        "last_observed_at": observed_at,
        "update_count": 1,
        "occurred": True,
        "local_date": local_date,
        "local_hour": local_hour,
        "local_weekday": local_weekday,
    }


def migrate(
    db: Session,
    table: str = "delay_observations_legacy",
    since: date | None = None,
    until: date | None = None,
    window_minutes: int = 60,
    dry_run: bool = False,
    settings: Settings | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Migrate legacy rows window by window. Re-running gives the same stored rows."""
    if not _IDENTIFIER.match(table):
        raise ValueError(f"Invalid table name: {table!r}")
    if window_minutes < 1:
        raise ValueError("window_minutes must be positive")
    settings = settings or get_settings()
    today = today or datetime.now(ZoneInfo("Europe/Budapest")).date()
    cutoff = today - timedelta(days=settings.event_retention_days)
    policy = SamplingPolicy.from_settings(settings)
    route_types = load_route_types(db)

    bounds = db.execute(
        text(f"SELECT MIN(observed_at) AS lo, MAX(observed_at) AS hi FROM {table}").columns(
            lo=_DT, hi=_DT
        )
    ).one()
    report: dict[str, Any] = {
        "dry_run": dry_run,
        "rows_read": 0,
        "kept": 0,
        "skipped": {},
        "events_written": 0,
    }
    if bounds.lo is None:
        return report
    start = _aware(bounds.lo)
    end = _aware(bounds.hi) + timedelta(microseconds=1)
    if since:
        start = max(start, datetime.combine(since, datetime.min.time(), tzinfo=UTC))
    if until:
        end = min(end, datetime.combine(until + timedelta(days=1), datetime.min.time(), tzinfo=UTC))

    query = text(
        "SELECT trip_id, route_id, stop_id, stop_sequence, delay_seconds, event_timestamp, "
        f"scheduled_timestamp, observed_at FROM {table} "
        "WHERE observed_at >= :lo AND observed_at < :hi ORDER BY observed_at"
    ).bindparams(bindparam("lo", type_=_DT), bindparam("hi", type_=_DT))
    query = query.columns(event_timestamp=_DT, scheduled_timestamp=_DT, observed_at=_DT)

    skipped: Counter[str] = Counter()
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if not pending:
            return
        if not dry_run:
            ensure_partitions(db, {event["service_date"] for event in pending})
            report["events_written"] += upsert_events(
                db, pending, settings.upsert_chunk_size, count_updates=False
            )
        pending.clear()

    window = timedelta(minutes=window_minutes)
    cursor = start
    while cursor < end:
        upper = min(cursor + window, end)
        # Fetch the window fully first: upserts commit, which must not interrupt a cursor.
        records = db.execute(query, {"lo": cursor, "hi": upper}).mappings().all()
        for record in records:
            report["rows_read"] += 1
            event = legacy_row_to_event(dict(record), route_types, policy, settings, cutoff)
            if isinstance(event, str):
                skipped[event] += 1
                continue
            report["kept"] += 1
            pending.append(event)
            if len(pending) >= settings.upsert_chunk_size:
                flush()
        flush()
        cursor = upper
    report["skipped"] = dict(skipped)
    return report


def format_report(report: dict[str, Any]) -> str:
    lines = [
        f"Legacy migration{' (dry run, nothing written)' if report['dry_run'] else ''}",
        f"Rows read: {report['rows_read']}",
        f"Rows kept: {report['kept']}",
    ]
    for reason, count in sorted(report["skipped"].items()):
        lines.append(f"Skipped {reason}: {count}")
    lines.append(f"Events written: {report['events_written']}")
    return "\n".join(lines)


def _date(value: str) -> date:
    return date.fromisoformat(value)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--table", default="delay_observations_legacy")
    parser.add_argument("--since", type=_date, help="UTC date, inclusive")
    parser.add_argument("--until", type=_date, help="UTC date, inclusive")
    parser.add_argument("--window-minutes", type=int, default=60)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    with SessionLocal() as db:
        report = migrate(
            db, args.table, args.since, args.until, args.window_minutes, args.dry_run
        )
    print(format_report(report))


if __name__ == "__main__":
    main()
