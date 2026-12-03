from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Float, case, cast, func, literal_column, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import DelayEvent, DelayRollup, Route, VehiclePosition

_LOCAL_TZ_NAME = "Europe/Budapest"
_LOCAL_TZ = ZoneInfo(_LOCAL_TZ_NAME)


def local_date_bound(value: date, end: bool = False) -> datetime:
    local = datetime.combine(value, time.max if end else time.min, tzinfo=_LOCAL_TZ)
    return local.astimezone(UTC)


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bool(bind) and bind.dialect.name == "postgresql"


def _median_expr(db: Session):
    column = DelayEvent.delay_seconds
    if _is_postgres(db):
        return func.percentile_cont(0.5).within_group(column.asc())
    return func.median(column)


def _count_filter(condition):
    """Portable COUNT(*) FILTER (WHERE condition): a SUM over a 0/1 CASE."""
    return func.sum(case((condition, 1), else_=0))


def _use_rollup(method: str, stop_id: str | None, dimension: str) -> bool:
    """The hourly rollup answers averages and percentages that do not involve stops.

    Medians are not additive, and the rollup has no stop column, so those use events.
    """
    return method == "average" and not stop_id and dimension != "stop_id"


def _today_local() -> date:
    return datetime.now(UTC).astimezone(_LOCAL_TZ).date()


def overview(db: Session) -> dict:
    now = datetime.now(UTC)
    latest = db.scalar(
        select(VehiclePosition.observed_at).order_by(VehiclePosition.observed_at.desc()).limit(1)
    )
    fresh_cutoff = now - timedelta(minutes=2)
    tracked_vehicles = (
        db.scalar(
            select(func.count(func.distinct(VehiclePosition.vehicle_id))).where(
                VehiclePosition.observed_at >= fresh_cutoff
            )
        )
        or 0
    )
    since = _today_local() - timedelta(days=get_settings().event_retention_days)
    observations, delay_sum, delayed_count = db.execute(
        select(
            func.sum(DelayRollup.sample_count),
            func.sum(DelayRollup.delay_sum),
            func.sum(DelayRollup.delayed_count),
        ).where(DelayRollup.local_date >= since)
    ).one()
    median_value = db.scalar(
        select(_median_expr(db)).where(DelayEvent.occurred, DelayEvent.local_date >= since)
    )
    if latest is not None and latest.tzinfo is None:
        latest = latest.replace(tzinfo=UTC)
    observations = int(observations or 0)
    has_values = observations > 0
    return {
        "tracked_vehicles": int(tracked_vehicles),
        "average_delay_seconds": int(delay_sum) / observations if has_values else None,
        "median_delay_seconds": float(median_value)
        if has_values and median_value is not None
        else None,
        "delayed_percent": (int(delayed_count or 0) / observations * 100) if has_values else None,
        "observations": observations,
        "last_vehicle_update": latest,
        "realtime_stale": latest is None or latest < fresh_cutoff,
    }


def by_line(db: Session) -> list[dict]:
    samples = func.sum(DelayRollup.sample_count)
    average = cast(func.sum(DelayRollup.delay_sum), Float) / samples
    rows = db.execute(
        select(
            DelayRollup.route_id.label("route_id"),
            average.label("average"),
            samples.label("sample_count"),
        )
        .group_by(DelayRollup.route_id)
        .order_by(average.desc())
    ).all()
    return [
        {
            "route_id": r.route_id,
            "average_delay_seconds": float(r.average),
            "sample_count": int(r.sample_count),
        }
        for r in rows
        if r.sample_count
    ]


def aggregate_delays(
    db: Session,
    dimension: str,
    route_id: str | None = None,
    vehicle_type: int | None = None,
    stop_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    hour: int | None = None,
    weekday: int | None = None,
    method: str = "average",
) -> list[dict]:
    if dimension not in {"route_id", "stop_id", "hour", "date"}:
        raise ValueError("Unsupported aggregation dimension")
    if method not in {"average", "median"}:
        raise ValueError("Aggregation must be 'average' or 'median'")
    threshold = get_settings().delay_threshold_seconds
    if _use_rollup(method, stop_id, dimension):
        query, table = _rollup_query(dimension, threshold), DelayRollup
    else:
        query, table = _event_query(db, dimension, threshold), DelayEvent
    if route_id:
        query = query.where(table.route_id == route_id)
    if vehicle_type is not None:
        query = query.where(table.vehicle_type == vehicle_type)
    if stop_id:
        query = query.where(table.stop_id == stop_id)
    if start_date:
        query = query.where(table.local_date >= start_date)
    if end_date:
        query = query.where(table.local_date <= end_date)
    if hour is not None:
        query = query.where(table.local_hour == hour)
    if weekday is not None:
        query = query.where(table.local_weekday == weekday)
    group_expr = _dimension_column(table, dimension)
    query = query.group_by(group_expr)
    output = []
    for r in db.execute(query).all():
        count = int(r.sample_count or 0)
        if count == 0:
            continue
        avg = float(r.average)
        median_value = float(r.median) if r.median is not None else avg
        if dimension == "hour":
            key = int(r.dimension)
        elif dimension == "date":
            key = r.dimension.isoformat() if hasattr(r.dimension, "isoformat") else r.dimension
        else:
            key = r.dimension if r.dimension is not None else "unknown"
        output.append(
            {
                dimension: key,
                "average_delay_seconds": avg,
                "median_delay_seconds": median_value,
                "max_delay_seconds": int(r.max),
                "sample_count": count,
                "on_time_percent": int(r.on_time_count or 0) / count * 100,
                "delayed_percent": int(r.delayed_count or 0) / count * 100,
                "aggregation": method,
                "value_seconds": median_value if method == "median" else avg,
            }
        )
    if dimension in {"hour", "date"}:
        return sorted(output, key=lambda item: item[dimension])
    return sorted(output, key=lambda item: item["value_seconds"], reverse=True)


def _dimension_column(table, dimension: str):
    if dimension == "hour":
        return table.local_hour
    if dimension == "date":
        return table.local_date
    # Inline the fallback: two bound parameters would make PostgreSQL see the SELECT and
    # GROUP BY expressions as different and reject the query.
    return func.coalesce(getattr(table, dimension), literal_column("'unknown'"))


def _rollup_query(dimension: str, threshold: int):
    """Hourly-rollup select. The median is the sample-weighted mean of the cell medians."""
    samples = func.sum(DelayRollup.sample_count)
    weighted = func.sum(
        case((DelayRollup.median_seconds.is_not(None), DelayRollup.median_seconds), else_=0)
        * DelayRollup.sample_count
    )
    median_samples = func.sum(
        case((DelayRollup.median_seconds.is_not(None), DelayRollup.sample_count), else_=0)
    )
    return select(
        _dimension_column(DelayRollup, dimension).label("dimension"),
        (cast(func.sum(DelayRollup.delay_sum), Float) / samples).label("average"),
        case((median_samples > 0, weighted / median_samples), else_=None).label("median"),
        func.max(DelayRollup.delay_max).label("max"),
        samples.label("sample_count"),
        func.sum(DelayRollup.on_time_count).label("on_time_count"),
        func.sum(DelayRollup.delayed_count).label("delayed_count"),
    )


def _event_query(db: Session, dimension: str, threshold: int):
    column = DelayEvent.delay_seconds
    return select(
        _dimension_column(DelayEvent, dimension).label("dimension"),
        func.avg(cast(column, Float)).label("average"),
        _median_expr(db).label("median"),
        func.max(column).label("max"),
        func.count(column).label("sample_count"),
        _count_filter((column >= -threshold) & (column <= threshold)).label("on_time_count"),
        _count_filter(column > threshold).label("delayed_count"),
    ).where(DelayEvent.occurred)


def list_routes(db: Session) -> list[dict]:
    return [
        {
            "route_id": r.route_id,
            "short_name": r.short_name,
            "long_name": r.long_name,
            "route_type": r.route_type,
        }
        for r in db.scalars(select(Route).order_by(Route.short_name)).all()
    ]
