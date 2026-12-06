import asyncio
import logging
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, inspect
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database import SessionLocal, engine
from app.models import IngestionRun, VehiclePosition, WeatherObservation
from app.services import delay_store
from app.services.bkk import BkkClient, normalize_trip_updates, normalize_vehicle_feed
from app.services.sampling import QuotaTracker, SamplingPolicy

logger = logging.getLogger(__name__)

SCHEMA_RETRY_SECONDS = 10
VEHICLE_CHUNK_SIZE = 1000
DAILY_CLEANUP_SECONDS = 86_400
REQUIRED_TABLES = {"delay_events", "delay_rollup_hourly", "vehicle_positions", "ingestion_runs"}
SKIP_UNSAMPLED = "unsampled"
SKIP_QUOTA = "quota"
SKIP_NO_PARTITION = "no_partition"


def _insert_ignoring_duplicates(db: Session, table, rows: list[dict[str, Any]]) -> int:
    dialect = db.get_bind().dialect.name
    insert = postgresql.insert if dialect == "postgresql" else sqlite.insert
    result = db.execute(
        insert(table)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["vehicle_id", "observed_at"])
        # rowcount is -1 for this statement on psycopg; count the inserted rows instead.
        .returning(table.c.vehicle_id)
    )
    return len(result.all())


def _store_vehicle_positions(db: Session, rows: list[dict[str, Any]]) -> int:
    ingested_at = datetime.now(UTC)
    stored = 0
    for start in range(0, len(rows), VEHICLE_CHUNK_SIZE):
        chunk = [
            {**item, "ingested_at": ingested_at}
            for item in rows[start : start + VEHICLE_CHUNK_SIZE]
        ]
        stored += _insert_ignoring_duplicates(db, VehiclePosition.__table__, chunk)
        db.commit()
    return stored


def _store_delay_events(db: Session, rows: list[dict[str, Any]]) -> tuple[int, Counter]:
    """Sample, normalize and upsert TripUpdate rows. Returns (rows written, skips by reason)."""
    settings = get_settings()
    skipped: Counter = Counter()
    today = delay_store.local_fields(datetime.now(UTC))[0]
    route_types = delay_store.load_route_types(db)
    policy = SamplingPolicy.from_settings(settings)
    since = today - timedelta(days=1)
    quota = QuotaTracker.build(
        delay_store.load_cell_counts(db, since),
        delay_store.load_known_events(db, since, {r["trip_id"] for r in rows if r.get("trip_id")}),
        settings.sampling_cell_daily_cap,
    )
    window = set(delay_store.partition_window(today, settings))
    events = []
    for item in rows:
        trip_id = item.get("trip_id")
        if not trip_id:
            skipped[delay_store.SKIP_MISSING_KEY] += 1
            continue
        vehicle_type = route_types.get(item.get("route_id"))
        if not policy.keeps(trip_id, vehicle_type):
            skipped[SKIP_UNSAMPLED] += 1
            continue
        stop_sequence = item.get("stop_sequence")

        def gate(service_date, local_date, local_hour, trip_id=trip_id, seq=stop_sequence):
            if service_date not in window:
                return SKIP_NO_PARTITION
            cell = (local_date, vehicle_type, local_hour)
            return None if quota.admit(service_date, trip_id, seq, cell) else SKIP_QUOTA

        event = delay_store.build_event(
            item, vehicle_type, item["observed_at"], settings, db, gate=gate
        )
        if isinstance(event, str):
            skipped[event] += 1
            continue
        events.append(event)
    written = delay_store.upsert_events(db, events, settings.upsert_chunk_size)
    return written, skipped


async def collect_once(client: BkkClient | None = None) -> dict[str, int | str]:
    client = client or BkkClient()
    counts = {"vehicles": 0, "delays": 0}
    enabled = get_settings().collect_feed_set
    for feed, key in (("VehiclePositions.pb", "vehicles"), ("TripUpdates.pb", "delays")):
        if feed not in enabled:
            continue
        started = datetime.now(UTC)
        with SessionLocal() as db:
            run = IngestionRun(source=feed, started_at=started, status="running")
            db.add(run)
            db.commit()
            try:
                message = await client.fetch(feed)
                skipped: Counter = Counter()
                if key == "vehicles":
                    count = _store_vehicle_positions(db, normalize_vehicle_feed(message))
                else:
                    count, skipped = _store_delay_events(db, normalize_trip_updates(message))
                run.status = "success"
                run.records_count = count
                run.finished_at = datetime.now(UTC)
                db.commit()
                counts[key] = count
                logger.info("Collected %s: stored=%d skipped=%s", feed, count, dict(skipped))
            except Exception as exc:
                db.rollback()
                run = db.get(IngestionRun, run.id)
                run.status = "failed"
                run.finished_at = datetime.now(UTC)
                # Do not persist URLs or provider exception text that can contain credentials.
                run.error_summary = type(exc).__name__
                db.commit()
                logger.warning("BKK feed collection failed for %s (%s)", feed, type(exc).__name__)
    return counts


def run_housekeeping(now: datetime | None = None) -> dict[str, int]:
    """Partitions, occurred sweep, recent rollups and live position pruning."""
    settings = get_settings()
    now = now or datetime.now(UTC)
    today = delay_store.local_fields(now)[0]
    counts: dict[str, int] = {}
    with SessionLocal() as db:
        counts["partitions"] = len(
            delay_store.ensure_partitions(db, delay_store.partition_window(today, settings))
        )
        counts["occurred"] = delay_store.mark_occurred(db, now, settings.occurred_grace_seconds)
        counts["rollup_rows"] = delay_store.refresh_recent_rollups(
            db, today, settings.delay_threshold_seconds
        )
        cutoff = now - timedelta(hours=settings.vehicle_position_retention_hours)
        counts["vehicles"] = delay_store.prune_vehicle_positions(db, cutoff)
    return counts


def cleanup_history() -> dict[str, int]:
    """Daily retention: expired event partitions, old rollups and weather rows."""
    settings = get_settings()
    now = datetime.now(UTC)
    today = delay_store.local_fields(now)[0]
    with SessionLocal() as db:
        counts = {
            "delays": delay_store.drop_expired_partitions(db, today, settings.event_retention_days),
            "rollups": delay_store.prune_rollups(db, settings.rollup_retention_days, today),
        }
        cutoff = now - timedelta(days=settings.retention_days)
        result = db.execute(
            delete(WeatherObservation).where(WeatherObservation.observed_at < cutoff)
        )
        counts["weather"] = result.rowcount or 0
        db.commit()
    return counts


def _schema_ready() -> bool:
    try:
        return REQUIRED_TABLES <= set(inspect(engine).get_table_names())
    except Exception as exc:
        logger.warning("Database schema check failed (%s)", type(exc).__name__)
        return False


def _safe(step: str, function, *args) -> None:
    try:
        result = function(*args)
        logger.info("%s: %s", step, result)
    except Exception as exc:
        logger.warning("%s failed (%s)", step, type(exc).__name__)


async def run_collector() -> None:
    interval = get_settings().bkk_poll_interval_seconds
    housekeeping_interval = get_settings().housekeeping_interval_seconds
    loop = asyncio.get_running_loop()
    while not _schema_ready():
        logger.warning(
            "Database tables are missing (migrations not applied yet?); retrying in %ds",
            SCHEMA_RETRY_SECONDS,
        )
        await asyncio.sleep(SCHEMA_RETRY_SECONDS)
    logger.info("Collector started; feeds: %s", get_settings().collect_feeds)
    last_housekeeping = last_cleanup = float("-inf")
    while True:
        now = loop.time()
        if now - last_housekeeping >= housekeeping_interval:
            _safe("Housekeeping", run_housekeeping)
            last_housekeeping = now
        if now - last_cleanup >= DAILY_CLEANUP_SECONDS:
            _safe("Daily cleanup", cleanup_history)
            last_cleanup = now
        try:
            await collect_once()
        except Exception as exc:
            logger.warning("Collection cycle failed (%s)", type(exc).__name__)
        await asyncio.sleep(interval)


if __name__ == "__main__":
    logging.basicConfig(level=get_settings().log_level.upper())
    # httpx logs full request URLs at INFO, and the BKK key travels in the query string.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run_collector())
