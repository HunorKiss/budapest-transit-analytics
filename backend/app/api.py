import logging
from datetime import UTC, date, datetime, timedelta
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database import get_db
from app.ml import UnsupportedVehicleType, excluded_vehicle_types
from app.ml import model_status as read_model_status
from app.ml import predict as predict_delay
from app.models import (
    DelayEvent,
    DelayRollup,
    IngestionRun,
    Route,
    Stop,
    VehiclePosition,
)
from app.services.analytics import aggregate_delays, list_routes, overview
from app.services.weather import WeatherClient, weather_at

router = APIRouter(prefix="/api/v1")
logger = logging.getLogger("app.api")


def _log_weather_failure(context: str, exc: Exception) -> None:
    """Log why Open-Meteo failed: exception type and HTTP status only, never the URL."""
    status = f" HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else ""
    logger.warning("Open-Meteo request failed for %s (%s%s)", context, type(exc).__name__, status)


@router.get("/health")
def health():
    return {"status": "ok", "service": "budapest-transit-analytics"}


@router.get("/vehicles")
def vehicles(line: str | None = None, db: Session = Depends(get_db)):
    cutoff = datetime.now(UTC) - timedelta(minutes=10)
    query = select(VehiclePosition).where(VehiclePosition.observed_at >= cutoff)
    if line:
        query = query.where(VehiclePosition.route_id == line)
    positions = db.scalars(query.order_by(VehiclePosition.observed_at.desc())).all()
    latest_by_vehicle = {}
    for p in positions:
        latest_by_vehicle.setdefault(p.vehicle_id, p)
    current_positions = list(latest_by_vehicle.values())
    route_ids = {p.route_id for p in current_positions if p.route_id}
    trip_ids = {p.trip_id for p in current_positions if p.trip_id}
    route_types = (
        {
            route_id: route_type
            for route_id, route_type in db.execute(
                select(Route.route_id, Route.route_type).where(Route.route_id.in_(route_ids))
            ).all()
        }
        if route_ids
        else {}
    )
    delays = {}
    if trip_ids:
        now = datetime.now(UTC)
        delay_rows = db.execute(
            select(DelayEvent.trip_id, DelayEvent.delay_seconds)
            .where(
                DelayEvent.trip_id.in_(trip_ids),
                DelayEvent.service_date >= now.date() - timedelta(days=1),
                DelayEvent.last_observed_at >= now - timedelta(minutes=5),
            )
            .order_by(DelayEvent.last_observed_at.desc())
        ).all()
        for trip_id, delay_seconds in delay_rows:
            delays.setdefault(trip_id, delay_seconds)
    return [
        {
            "vehicle_id": p.vehicle_id,
            "trip_id": p.trip_id,
            "route_id": p.route_id,
            "vehicle_type": route_types.get(p.route_id),
            "latitude": p.latitude,
            "longitude": p.longitude,
            "bearing": p.bearing,
            "speed": p.speed,
            "delay_seconds": delays.get(p.trip_id),
            "observed_at": p.observed_at,
        }
        for p in current_positions
    ]


@router.get("/routes")
def routes(db: Session = Depends(get_db)):
    return list_routes(db)


@router.get("/stops")
def stops(db: Session = Depends(get_db)):
    return [
        {"stop_id": s.stop_id, "name": s.name, "latitude": s.latitude, "longitude": s.longitude}
        for s in db.scalars(
            select(Stop).where(Stop.latitude.is_not(None), Stop.longitude.is_not(None))
        ).all()
    ]


@router.get("/analytics/overview")
def analytics_overview(db: Session = Depends(get_db)):
    return overview(db)


@router.get("/analytics/delays/by-line")
def delays_by_line(
    route_id: str | None = None,
    vehicle_type: int | None = None,
    stop_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    hour: int | None = Query(default=None, ge=0, le=23),
    weekday: int | None = Query(default=None, ge=0, le=6),
    aggregation: Literal["average", "median"] = "average",
    db: Session = Depends(get_db),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="end_date must not precede start_date")
    return aggregate_delays(
        db,
        "route_id",
        route_id=route_id,
        vehicle_type=vehicle_type,
        stop_id=stop_id,
        start_date=start_date,
        end_date=end_date,
        hour=hour,
        weekday=weekday,
        method=aggregation,
    )


@router.get("/analytics/delays/by-stop")
def delays_by_stop(
    route_id: str | None = None,
    vehicle_type: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    aggregation: Literal["average", "median"] = "average",
    db: Session = Depends(get_db),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="end_date must not precede start_date")
    return aggregate_delays(
        db,
        "stop_id",
        route_id=route_id,
        vehicle_type=vehicle_type,
        start_date=start_date,
        end_date=end_date,
        method=aggregation,
    )


@router.get("/analytics/delays/by-hour")
def delays_by_hour(
    route_id: str | None = None,
    vehicle_type: int | None = None,
    stop_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    weekday: int | None = Query(default=None, ge=0, le=6),
    aggregation: Literal["average", "median"] = "average",
    db: Session = Depends(get_db),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="end_date must not precede start_date")
    return aggregate_delays(
        db,
        "hour",
        route_id=route_id,
        vehicle_type=vehicle_type,
        stop_id=stop_id,
        start_date=start_date,
        end_date=end_date,
        weekday=weekday,
        method=aggregation,
    )


@router.get("/analytics/delays/by-date")
def delays_by_date(
    route_id: str | None = None,
    vehicle_type: int | None = None,
    stop_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    weekday: int | None = Query(default=None, ge=0, le=6),
    aggregation: Literal["average", "median"] = "average",
    db: Session = Depends(get_db),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="end_date must not precede start_date")
    return aggregate_delays(
        db,
        "date",
        route_id=route_id,
        vehicle_type=vehicle_type,
        stop_id=stop_id,
        start_date=start_date,
        end_date=end_date,
        weekday=weekday,
        method=aggregation,
    )


@router.get("/analytics/delays")
def delay_observations(
    limit: int = Query(default=100, ge=1, le=1000),
    route_id: str | None = None,
    vehicle_type: int | None = None,
    stop_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="end_date must not precede start_date")
    query = select(DelayEvent).where(DelayEvent.occurred)
    if route_id:
        query = query.where(DelayEvent.route_id == route_id)
    if vehicle_type is not None:
        query = query.where(DelayEvent.vehicle_type == vehicle_type)
    if stop_id:
        query = query.where(DelayEvent.stop_id == stop_id)
    if start_date:
        query = query.where(DelayEvent.local_date >= start_date)
    if end_date:
        query = query.where(DelayEvent.local_date <= end_date)
    rows = db.scalars(query.order_by(DelayEvent.last_observed_at.desc()).limit(limit)).all()
    return [
        {
            "trip_id": r.trip_id,
            "route_id": r.route_id,
            "stop_id": r.stop_id,
            "delay_seconds": r.delay_seconds,
            "observed_at": r.last_observed_at,
        }
        for r in rows
    ]


@router.get("/weather/current")
async def current_weather():
    try:
        return await WeatherClient().current()
    except Exception as exc:
        _log_weather_failure("current weather", exc)
        raise HTTPException(
            status_code=503, detail="Weather provider is temporarily unavailable"
        ) from exc


@router.get("/weather/history")
async def historical_weather(start_date: date, end_date: date):
    if end_date < start_date or (end_date - start_date).days > 31:
        raise HTTPException(
            status_code=422, detail="Choose an ordered date range of at most 32 days"
        )
    try:
        return await WeatherClient().history(start_date, end_date)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="Weather archive is temporarily unavailable"
        ) from exc


@router.get("/predictions/model-status")
def model_status(db: Session = Depends(get_db)):
    status = read_model_status()
    status["collected_observations"] = (
        int(db.scalar(select(func.sum(DelayRollup.sample_count))) or 0)
    )
    return status


@router.get("/predictions/delay")
async def prediction_delay(
    route_id: str,
    stop_id: str | None = None,
    stop_sequence: int | None = None,
    at: datetime | None = None,
    db: Session = Depends(get_db),
):
    requested_time = at or datetime.now(UTC)
    status = read_model_status()
    if not status.get("available"):
        raise HTTPException(
            status_code=503, detail=status.get("reason", "No evaluated model is available")
        )
    route = db.get(Route, route_id)
    if route is not None and route.route_type in excluded_vehicle_types():
        raise HTTPException(
            status_code=422,
            detail=(
                "No delay prediction for this vehicle type: BKK reports a constant 0 delay "
                "for it, so there is nothing to predict."
            ),
        )
    # Weather is an optional input: without a forecast the prediction is made without
    # weather features (as in training when no weather row exists), not refused.
    try:
        weather = weather_at(await WeatherClient().current(), requested_time)
    except Exception as exc:
        _log_weather_failure("prediction", exc)
        weather = None
    try:
        return predict_delay(
            route_id,
            stop_id,
            stop_sequence,
            requested_time,
            weather,
            route.route_type if route else None,
        )
    except UnsupportedVehicleType as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="Prediction context is temporarily unavailable"
        ) from exc


@router.get("/system/data-status")
def data_status(db: Session = Depends(get_db)):
    settings = get_settings()
    latest = db.scalar(
        select(VehiclePosition.observed_at).order_by(VehiclePosition.observed_at.desc()).limit(1)
    )
    if latest is not None and latest.tzinfo is None:
        latest = latest.replace(tzinfo=UTC)
    is_fresh = latest is not None and latest >= datetime.now(UTC) - timedelta(minutes=2)
    runs = db.scalars(select(IngestionRun).order_by(IngestionRun.started_at.desc()).limit(6)).all()
    return {
        "bkk_configured": bool(settings.bkk_api_key),
        "realtime_last_observation": latest,
        "realtime_available": is_fresh,
        "weather_provider": "Open-Meteo",
        "historical_note": "Realtime history begins when local collection is started.",
        "recent_ingestion_runs": [
            {
                "source": run.source,
                "status": run.status,
                "started_at": run.started_at,
                "finished_at": run.finished_at,
                "records_count": run.records_count,
                "error": run.error_summary,
            }
            for run in runs
        ],
    }
