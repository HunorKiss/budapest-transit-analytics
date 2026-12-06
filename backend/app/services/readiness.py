"""Data readiness: is there enough varied, occurred delay data to train a model?"""
import math
from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import DelayEvent

WEEKDAY_CALENDAR_DAYS = 1.4  # calendar days per weekday day (7 / 5)
WEEKEND_CALENDAR_DAYS = 3.5  # calendar days per weekend day (7 / 2)


def parse_int_list(value: str) -> list[int]:
    """Parse "0,1,3,11" or ranges such as "4-9,12" into a sorted list of ints."""
    result: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        low, sep, high = part.partition("-")
        if sep:
            result.update(range(int(low), int(high) + 1))
        else:
            result.add(int(low))
    return sorted(result)


def compute_readiness(db: Session, settings: Settings, today: date | None = None) -> dict:
    """Evaluate the READY_* thresholds over occurred events. Missing data is never invented."""
    # Vehicle types that are excluded from training do not count towards readiness.
    usable = [DelayEvent.occurred.is_(True)]
    excluded = settings.excluded_vehicle_type_set
    if excluded:
        usable.append(
            or_(DelayEvent.vehicle_type.is_(None), DelayEvent.vehicle_type.not_in(excluded))
        )
    rows = db.execute(
        select(
            DelayEvent.local_date,
            DelayEvent.vehicle_type,
            DelayEvent.local_hour,
            func.count(),
        )
        .where(*usable)
        .group_by(DelayEvent.local_date, DelayEvent.vehicle_type, DelayEvent.local_hour)
    ).all()

    per_day: dict[date, int] = {}
    for local_date, _type, _hour, count in rows:
        per_day[local_date] = per_day.get(local_date, 0) + count
    covered = {d for d, n in per_day.items() if n >= settings.ready_min_events_per_day}
    weekday_days = sum(1 for d in covered if d.weekday() < 5)
    weekend_days = len(covered) - weekday_days

    per_type: dict[int, int] = {}
    per_hour = dict.fromkeys(range(24), 0)
    covered_type: dict[int, int] = {}
    covered_hour = dict.fromkeys(range(24), 0)
    total = 0
    covered_total = 0
    for local_date, vehicle_type, local_hour, count in rows:
        total += count
        per_hour[local_hour] = per_hour.get(local_hour, 0) + count
        if vehicle_type is not None:
            per_type[vehicle_type] = per_type.get(vehicle_type, 0) + count
        if local_date in covered:
            covered_total += count
            covered_hour[local_hour] = covered_hour.get(local_hour, 0) + count
            if vehicle_type is not None:
                covered_type[vehicle_type] = covered_type.get(vehicle_type, 0) + count

    n_covered = len(covered)

    def rate(count: int) -> float:
        return count / n_covered if n_covered else 0.0

    required_types = parse_int_list(settings.ready_required_vehicle_types)
    required_hours = parse_int_list(settings.ready_required_hours)
    min_type, min_hour = settings.ready_min_events_per_type, settings.ready_min_events_per_hour
    under_types = [t for t in required_types if per_type.get(t, 0) < min_type]
    under_hours = [h for h in required_hours if per_hour.get(h, 0) < min_hour]

    reasons: list[str] = []
    # Each shortfall: (calendar days if known, events missing, per-day rate used for it).
    needs: list[tuple[float | None, float, float]] = []
    if n_covered < settings.ready_min_days:
        missing = settings.ready_min_days - n_covered
        reasons.append(
            f"covered days {n_covered} < {settings.ready_min_days} "
            f"(a day needs >= {settings.ready_min_events_per_day} events)"
        )
        needs.append((float(missing), 0, 0))
    if weekday_days < settings.ready_min_weekday_days:
        missing = settings.ready_min_weekday_days - weekday_days
        reasons.append(f"weekday days {weekday_days} < {settings.ready_min_weekday_days}")
        needs.append((missing * WEEKDAY_CALENDAR_DAYS, 0, 0))
    if weekend_days < settings.ready_min_weekend_days:
        missing = settings.ready_min_weekend_days - weekend_days
        reasons.append(f"weekend days {weekend_days} < {settings.ready_min_weekend_days}")
        needs.append((missing * WEEKEND_CALENDAR_DAYS, 0, 0))
    if total < settings.ready_min_events:
        reasons.append(f"events {total} < {settings.ready_min_events}")
        needs.append((None, settings.ready_min_events - total, rate(covered_total)))
    for vehicle_type in under_types:
        have = per_type.get(vehicle_type, 0)
        reasons.append(
            f"vehicle type {vehicle_type}: {have} events < {settings.ready_min_events_per_type}"
        )
        needs.append((None, min_type - have, rate(covered_type.get(vehicle_type, 0))))
    for hour in under_hours:
        have = per_hour.get(hour, 0)
        reasons.append(f"hour {hour}: {have} events < {settings.ready_min_events_per_hour}")
        needs.append((None, min_hour - have, rate(covered_hour.get(hour, 0))))

    ready = not reasons
    estimate: int | None = 0
    if not ready:
        days_needed = 0.0
        for calendar_days, missing_events, per_day_rate in needs:
            if calendar_days is None:
                if per_day_rate <= 0:
                    days_needed = math.inf
                    break
                calendar_days = missing_events / per_day_rate
            days_needed = max(days_needed, calendar_days)
        estimate = None if math.isinf(days_needed) else math.ceil(days_needed)

    return {
        "ready": ready,
        "verdict": "READY" if ready else "NOT READY",
        "reasons": reasons,
        "total_events": total,
        "covered_days": n_covered,
        "weekday_days": weekday_days,
        "weekend_days": weekend_days,
        "events_per_vehicle_type": dict(sorted(per_type.items())),
        "events_per_hour": dict(sorted(per_hour.items())),
        "rate_per_covered_day": {
            "overall": rate(covered_total),
            "per_vehicle_type": {t: rate(c) for t, c in sorted(covered_type.items())},
            "per_hour": {h: rate(c) for h, c in sorted(covered_hour.items())},
        },
        "under_covered_vehicle_types": under_types,
        "under_covered_hours": under_hours,
        "estimated_additional_days": estimate,
    }


def format_report(report: dict) -> str:
    lines = [
        f"Verdict: {report['verdict']}",
        f"Occurred events: {report['total_events']}",
        f"Covered days: {report['covered_days']} "
        f"(weekday {report['weekday_days']}, weekend {report['weekend_days']})",
        "Events per vehicle type: "
        + (", ".join(f"{t}={c}" for t, c in report["events_per_vehicle_type"].items()) or "none"),
        "Events per local hour: "
        + ", ".join(f"{h}={c}" for h, c in report["events_per_hour"].items()),
        f"Events per covered day: {report['rate_per_covered_day']['overall']:.0f}",
    ]
    per_type = report["rate_per_covered_day"]["per_vehicle_type"]
    if per_type:
        lines.append(
            "  per vehicle type: " + ", ".join(f"{t}={r:.0f}" for t, r in per_type.items())
        )
    per_hour = report["rate_per_covered_day"]["per_hour"]
    if per_hour:
        lines.append("  per hour: " + ", ".join(f"{h}={r:.0f}" for h, r in per_hour.items()))
    if report["under_covered_vehicle_types"]:
        lines.append(f"Under-covered vehicle types: {report['under_covered_vehicle_types']}")
    if report["under_covered_hours"]:
        lines.append(f"Under-covered hours: {report['under_covered_hours']}")
    if report["reasons"]:
        lines.append("Reasons:")
        lines.extend(f"  - {reason}" for reason in report["reasons"])
    estimate = report["estimated_additional_days"]
    if report["ready"]:
        lines.append("No additional data needed.")
    elif estimate is None:
        lines.append("Estimate: cannot estimate (measured events per day is 0).")
    else:
        lines.append(f"Estimate: about {estimate} more calendar days.")
    return "\n".join(lines)
