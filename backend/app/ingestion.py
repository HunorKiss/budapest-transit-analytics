import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from app.core.config import get_settings
from app.database import SessionLocal
from app.models import DelayObservation, IngestionRun, VehiclePosition, WeatherObservation
from app.services.bkk import BkkClient, normalize_trip_updates, normalize_vehicle_feed
from app.services.delay import calculate_delay
from app.services.gtfs import scheduled_stop_timestamp

logger = logging.getLogger(__name__)


async def collect_once() -> dict[str, int | str]:
    client = BkkClient()
    counts = {"vehicles": 0, "delays": 0}
    for feed, normalize, model in (
        ("VehiclePositions.pb", normalize_vehicle_feed, VehiclePosition),
        ("TripUpdates.pb", normalize_trip_updates, DelayObservation),
    ):
        started = datetime.now(UTC)
        with SessionLocal() as db:
            run = IngestionRun(source=feed, started_at=started, status="running")
            db.add(run)
            db.commit()
            try:
                message = await client.fetch(feed)
                rows = normalize(message)
                count = 0
                for item in rows:
                    if model is VehiclePosition:
                        exists = db.scalar(
                            select(VehiclePosition.id).where(
                                VehiclePosition.vehicle_id == item["vehicle_id"],
                                VehiclePosition.observed_at == item["observed_at"],
                            )
                        )
                        if exists:
                            continue
                        db.add(VehiclePosition(**item, ingested_at=datetime.now(UTC)))
                    else:
                        service_date = item.pop("service_date", None)
                        scheduled = (
                            scheduled_stop_timestamp(
                                db,
                                item["trip_id"],
                                item["stop_id"],
                                item["stop_sequence"],
                                service_date,
                            )
                            if item.get("trip_id")
                            else None
                        )
                        item["scheduled_timestamp"] = scheduled
                        actual = item.get("event_timestamp")
                        item["delay_seconds"] = calculate_delay(
                            item.get("delay_seconds"),
                            int(actual.timestamp()) if actual else None,
                            int(scheduled.timestamp()) if scheduled else None,
                        )
                        db.add(DelayObservation(**item))
                    count += 1
                run.status = "success"
                run.records_count = count
                run.finished_at = datetime.now(UTC)
                db.commit()
                counts["vehicles" if model is VehiclePosition else "delays"] = count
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


async def run_collector() -> None:
    interval = get_settings().bkk_poll_interval_seconds
    last_cleanup = 0.0
    while True:
        await collect_once()
        if asyncio.get_running_loop().time() - last_cleanup >= 86_400:
            cleanup_history()
            last_cleanup = asyncio.get_running_loop().time()
        await asyncio.sleep(interval)


def cleanup_history() -> dict[str, int]:
    cutoff = datetime.now(UTC) - timedelta(days=get_settings().retention_days)
    counts = {}
    with SessionLocal() as db:
        for name, model in (
            ("vehicles", VehiclePosition),
            ("delays", DelayObservation),
            ("weather", WeatherObservation),
        ):
            result = db.execute(delete(model).where(model.observed_at < cutoff))
            counts[name] = result.rowcount or 0
        db.commit()
    return counts


if __name__ == "__main__":
    asyncio.run(run_collector())
