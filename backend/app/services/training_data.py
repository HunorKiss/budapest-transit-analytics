"""Stratified, deterministic training sample drawn from occurred delay events.

Cells are (local_date, vehicle_type, local_hour). Every cell gets the same quota level L
(water-filling) so busy cells cannot crowd out quiet ones, while the total stays bounded.
"""
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.models import DelayEvent

Cell = tuple  # (local_date, vehicle_type, local_hour)


def plan_cell_quotas(cell_counts: Mapping[Cell, int], max_rows: int, cell_cap: int) -> dict:
    """Water-filling: largest level L <= cell_cap with sum(min(count, L)) <= max_rows.

    Small cells keep everything they have; large cells are cut to L. Quotas never exceed
    the available counts.
    """
    counts = {cell: count for cell, count in cell_counts.items() if count > 0}

    def total(level: int) -> int:
        return sum(min(count, level) for count in counts.values())

    low, high = 0, max(0, cell_cap)
    while low < high:
        mid = (low + high + 1) // 2
        if total(mid) <= max_rows:
            low = mid
        else:
            high = mid - 1
    return {cell: min(count, low) for cell, count in counts.items() if min(count, low) > 0}


def _usable_filters(settings: Settings, since_local_date: date) -> list:
    filters = [
        DelayEvent.occurred.is_(True),
        DelayEvent.delay_seconds.is_not(None),
        DelayEvent.delay_seconds >= settings.delay_min_seconds,
        DelayEvent.delay_seconds <= settings.delay_max_seconds,
        DelayEvent.local_date >= since_local_date,
    ]
    excluded = settings.excluded_vehicle_type_set
    if excluded:
        # NULL must stay usable: "vehicle_type NOT IN (...)" alone would drop NULL rows.
        filters.append(
            or_(DelayEvent.vehicle_type.is_(None), DelayEvent.vehicle_type.not_in(excluded))
        )
    return filters


def _order_expression(db: Session):
    """Deterministic pseudo-random order inside a cell."""
    if db.get_bind().dialect.name == "postgresql":
        return func.md5(DelayEvent.trip_id + ":" + cast(DelayEvent.stop_sequence, String))
    return (DelayEvent.stop_sequence * 7919 + func.length(DelayEvent.trip_id) * 104729) % 65521


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def sample_training_rows(
    db: Session, settings: Settings | None = None, today: date | None = None
) -> tuple[Iterator[dict], dict]:
    """Return (row iterator, summary). Counts and quotas are computed up front.

    Rows are only occurred, non-null, in-bounds events of vehicle types that are not in
    ``TRAIN_EXCLUDED_VEHICLE_TYPES``. Excluded types take no part in the quota budget. The iterator streams cell by cell;
    chronological ordering and the train/validation split happen later in ``train_rows``.
    """
    settings = settings or get_settings()
    today = today or datetime.now(ZoneInfo("Europe/Budapest")).date()
    since = today - timedelta(days=settings.event_lookback_days)
    filters = _usable_filters(settings, since)
    grouped = db.execute(
        select(
            DelayEvent.local_date,
            DelayEvent.vehicle_type,
            DelayEvent.local_hour,
            func.count(),
        )
        .where(*filters)
        .group_by(DelayEvent.local_date, DelayEvent.vehicle_type, DelayEvent.local_hour)
    )
    cell_counts = {(row[0], row[1], row[2]): row[3] for row in grouped}
    quotas = plan_cell_quotas(cell_counts, settings.train_max_rows, settings.train_cell_cap)
    excluded = settings.excluded_vehicle_type_set
    excluded_rows = (
        db.scalar(
            select(func.count()).where(
                *_usable_filters(settings, since)[:-1], DelayEvent.vehicle_type.in_(excluded)
            )
        )
        if excluded
        else 0
    )
    summary = {
        "excluded_vehicle_types": sorted(excluded),
        "excluded_rows": int(excluded_rows or 0),
        "cells": len(quotas),
        "available_cells": len(cell_counts),
        "available_rows": sum(cell_counts.values()),
        "rows": sum(quotas.values()),
        "days": len({cell[0] for cell in quotas}),
        "vehicle_types": sorted({cell[1] for cell in quotas if cell[1] is not None}),
        "hours": sorted({cell[2] for cell in quotas}),
        "level": max(quotas.values(), default=0),
    }
    order = _order_expression(db)
    bucket_time = func.coalesce(DelayEvent.event_timestamp, DelayEvent.last_observed_at)

    def rows() -> Iterator[dict]:
        for cell in sorted(quotas, key=lambda c: (c[0], -1 if c[1] is None else c[1], c[2])):
            local_date, vehicle_type, local_hour = cell
            type_filter = (
                DelayEvent.vehicle_type.is_(None)
                if vehicle_type is None
                else DelayEvent.vehicle_type == vehicle_type
            )
            statement = (
                select(
                    DelayEvent.service_date,
                    DelayEvent.trip_id,
                    DelayEvent.route_id,
                    DelayEvent.stop_id,
                    DelayEvent.stop_sequence,
                    DelayEvent.delay_seconds,
                    DelayEvent.vehicle_type,
                    bucket_time.label("observed_at"),
                )
                .where(
                    *filters,
                    DelayEvent.local_date == local_date,
                    DelayEvent.local_hour == local_hour,
                    type_filter,
                )
                .order_by(order, DelayEvent.trip_id, DelayEvent.stop_sequence)
                .limit(quotas[cell])
            )
            for record in db.execute(statement):
                observed_at = record.observed_at
                if isinstance(observed_at, str):  # SQLite returns coalesce() as text
                    observed_at = datetime.fromisoformat(observed_at)
                yield {
                    # trip identity lets cross-validation keep one trip's stops together
                    "service_date": record.service_date,
                    "trip_id": record.trip_id,
                    "route_id": record.route_id,
                    "stop_id": record.stop_id,
                    "stop_sequence": record.stop_sequence,
                    "delay_seconds": record.delay_seconds,
                    "observed_at": _aware(observed_at),
                    "vehicle_type": record.vehicle_type,
                }

    return rows(), summary
