from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Float, Integer, case, cast, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import DelayObservation, Route, VehiclePosition

_LOCAL_TZ_NAME = "Europe/Budapest"
_LOCAL_TZ = ZoneInfo(_LOCAL_TZ_NAME)


def local_date_bound(value: date, end: bool = False) -> datetime:
    local = datetime.combine(value, time.max if end else time.min, tzinfo=_LOCAL_TZ)
    return local.astimezone(UTC)


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bool(bind) and bind.dialect.name == "postgresql"


def _local_ts(db: Session):
    """Return observed_at expressed in Europe/Budapest local wall-clock time."""
    # Postgres: observed_at (timestamptz) AT TIME ZONE 'Europe/Budapest' yields the
    # local timestamp; func.timezone(zone, ts) is the functional spelling.
    return func.timezone(_LOCAL_TZ_NAME, DelayObservation.observed_at)


def _local_hour(db: Session):
    if _is_postgres(db):
        return cast(func.extract("hour", _local_ts(db)), Integer)
    return func.budapest_hour(DelayObservation.observed_at)


def _local_weekday(db: Session):
    # Python weekday(): Monday=0..Sunday=6. Postgres extract(dow): Sunday=0..Saturday=6.
    if _is_postgres(db):
        iso_dow = func.extract("isodow", _local_ts(db))  # Monday=1..Sunday=7
        return cast(iso_dow - 1, Integer)
    return func.budapest_weekday(DelayObservation.observed_at)


def _local_date(db: Session):
    if _is_postgres(db):
        # to_char keeps the YYYY-MM-DD string shape the frontend/tests expect.
        return func.to_char(_local_ts(db), "YYYY-MM-DD")
    return func.budapest_date(DelayObservation.observed_at)


def _median_expr(db: Session):
    column = DelayObservation.delay_seconds
    if _is_postgres(db):
        return func.percentile_cont(0.5).within_group(column.asc())
    return func.median(column)


def _count_filter(condition):
    """Portable COUNT(*) FILTER (WHERE condition): a SUM over a 0/1 CASE."""
    return func.sum(case((condition, 1), else_=0))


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

    threshold = get_settings().delay_threshold_seconds
    column = DelayObservation.delay_seconds
    delayed_condition = column > threshold
    row = db.execute(
        select(
            func.count(column),
            func.avg(cast(column, Float)),
            _median_expr(db),
            _count_filter(delayed_condition),
        ).where(column.is_not(None))
    ).one()
    observations, average, median_value, delayed_count = row

    if latest is not None and latest.tzinfo is None:
        latest = latest.replace(tzinfo=UTC)
    observations = int(observations or 0)
    has_values = observations > 0
    return {
        "tracked_vehicles": int(tracked_vehicles),
        "average_delay_seconds": float(average) if has_values and average is not None else None,
        "median_delay_seconds": float(median_value)
        if has_values and median_value is not None
        else None,
        "delayed_percent": (int(delayed_count or 0) / observations * 100) if has_values else None,
        "observations": observations,
        "last_vehicle_update": latest,
        "realtime_stale": latest is None or latest < fresh_cutoff,
    }


def by_line(db: Session) -> list[dict]:
    column = DelayObservation.delay_seconds
    route_key = func.coalesce(DelayObservation.route_id, "unknown")
    rows = db.execute(
        select(
            route_key.label("route_id"),
            func.avg(cast(column, Float)).label("average"),
            func.count(column).label("sample_count"),
        )
        .where(column.is_not(None))
        .group_by(route_key)
        .order_by(func.avg(cast(column, Float)).desc())
    ).all()
    return [
        {
            "route_id": r.route_id,
            "average_delay_seconds": float(r.average),
            "sample_count": int(r.sample_count),
        }
        for r in rows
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
    column = DelayObservation.delay_seconds
    hour_expr = _local_hour(db)
    weekday_expr = _local_weekday(db)

    if dimension == "hour":
        group_expr = hour_expr
    elif dimension == "date":
        group_expr = _local_date(db)
    else:
        group_expr = func.coalesce(getattr(DelayObservation, dimension), "unknown")

    average_expr = func.avg(cast(column, Float))
    median_expr = _median_expr(db)
    on_time_count = _count_filter((column >= -threshold) & (column <= threshold))
    delayed_count = _count_filter(column > threshold)
    sample_count = func.count(column)

    query = select(
        group_expr.label("dimension"),
        average_expr.label("average"),
        median_expr.label("median"),
        func.max(column).label("max"),
        sample_count.label("sample_count"),
        on_time_count.label("on_time_count"),
        delayed_count.label("delayed_count"),
    ).where(column.is_not(None))

    if route_id:
        query = query.where(DelayObservation.route_id == route_id)
    if vehicle_type is not None:
        query = query.where(
            DelayObservation.route_id.in_(
                select(Route.route_id).where(Route.route_type == vehicle_type)
            )
        )
    if stop_id:
        query = query.where(DelayObservation.stop_id == stop_id)
    if start_date:
        query = query.where(DelayObservation.observed_at >= local_date_bound(start_date))
    if end_date:
        query = query.where(DelayObservation.observed_at <= local_date_bound(end_date, end=True))
    if hour is not None:
        query = query.where(hour_expr == hour)
    if weekday is not None:
        query = query.where(weekday_expr == weekday)

    query = query.group_by(group_expr)

    output = []
    for r in db.execute(query).all():
        count = int(r.sample_count)
        if count == 0:
            continue
        avg = float(r.average)
        median_value = float(r.median) if r.median is not None else avg
        if dimension == "hour":
            key = int(r.dimension)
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
