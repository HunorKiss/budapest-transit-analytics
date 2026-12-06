from datetime import UTC, date, datetime, timedelta

from sqlalchemy import create_engine, insert
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.database import Base
from app.models import DelayEvent
from app.services.readiness import compute_readiness, format_report, parse_int_list

MONDAY = date(2026, 1, 5)
SETTINGS = Settings(
    _env_file=None,
    ready_min_events_per_day=50,
    ready_min_days=14,
    ready_min_weekday_days=8,
    ready_min_weekend_days=4,
    ready_min_events=1000,
    ready_required_vehicle_types="0,1,3,11",
    train_excluded_vehicle_types="",
    ready_min_events_per_type=200,
    ready_required_hours="4-23",
    ready_min_events_per_hour=40,
)


def _engine():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    return engine


def _fill(db, days, types=(0, 1, 3, 11), hours=range(4, 24), occurred=True, type_hours=None):
    rows = []
    for day in days:
        for vehicle_type in types:
            for hour in (type_hours or {}).get(vehicle_type, hours):
                ts = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
                rows.append(
                    {
                        "service_date": day,
                        "trip_id": f"t{vehicle_type}-{hour}",
                        "stop_sequence": 1,
                        "delay_seconds": 30,
                        "first_observed_at": ts,
                        "last_observed_at": ts,
                        "update_count": 1,
                        "occurred": occurred,
                        "vehicle_type": vehicle_type,
                        "local_date": day,
                        "local_hour": hour,
                        "local_weekday": day.weekday(),
                    }
                )
    if rows:
        db.execute(insert(DelayEvent), rows)
        db.commit()


def _days(count, skip_weekends=False):
    days = [MONDAY + timedelta(days=i) for i in range(count)]
    return [d for d in days if not (skip_weekends and d.weekday() >= 5)]


def test_empty_database_is_not_ready_and_cannot_estimate():
    db = Session(_engine())
    report = compute_readiness(db, SETTINGS)
    assert report["verdict"] == "NOT READY"
    assert report["estimated_additional_days"] is None
    assert report["reasons"]
    assert "cannot estimate" in format_report(report)


def test_two_full_weeks_is_ready():
    db = Session(_engine())
    _fill(db, _days(14))
    report = compute_readiness(db, SETTINGS)
    assert report["verdict"] == "READY", report["reasons"]
    assert report["covered_days"] == 14
    assert (report["weekday_days"], report["weekend_days"]) == (10, 4)
    assert report["estimated_additional_days"] == 0
    assert report["rate_per_covered_day"]["overall"] == 80
    assert format_report(report).startswith("Verdict: READY")


def test_prediction_only_events_do_not_count():
    db = Session(_engine())
    _fill(db, _days(14), occurred=False)
    report = compute_readiness(db, SETTINGS)
    assert report["total_events"] == 0 and report["verdict"] == "NOT READY"


def test_missing_weekend_days_reported_with_hand_computed_estimate():
    db = Session(_engine())
    _fill(db, _days(14, skip_weekends=True))
    report = compute_readiness(db, SETTINGS)
    assert report["verdict"] == "NOT READY"
    assert report["weekend_days"] == 0
    assert any("weekend days 0 < 4" in r for r in report["reasons"])
    assert any("covered days 10 < 14" in r for r in report["reasons"])
    # weekend: 4 missing x 3.5 = 14 calendar days beats 4 missing days and 200/80 events
    assert report["estimated_additional_days"] == 14
    assert "about 14 more calendar days" in format_report(report)


def test_missing_vehicle_type_without_data_cannot_be_estimated():
    db = Session(_engine())
    _fill(db, _days(14), types=(0, 1, 3))
    report = compute_readiness(db, SETTINGS)
    assert report["under_covered_vehicle_types"] == [11]
    assert any("vehicle type 11" in r for r in report["reasons"])
    assert report["estimated_additional_days"] is None


def test_thin_vehicle_type_estimate_uses_its_measured_rate():
    db = Session(_engine())
    _fill(db, _days(14), type_hours={11: range(4, 14)})
    report = compute_readiness(db, SETTINGS)
    assert report["under_covered_vehicle_types"] == [11]
    assert report["events_per_vehicle_type"][11] == 140
    # type 11 misses 60 events at 10 per covered day = 6 days; events shortfall 20 / 70 < 1
    assert report["estimated_additional_days"] == 6


def test_uncovered_hour_is_reported():
    db = Session(_engine())
    _fill(db, _days(14), hours=range(4, 23))
    report = compute_readiness(db, SETTINGS)
    assert report["under_covered_hours"] == [23]
    assert any("hour 23" in r for r in report["reasons"])
    assert report["events_per_hour"][23] == 0


def test_default_thresholds_come_from_settings():
    db = Session(_engine())
    _fill(db, _days(14))
    assert compute_readiness(db, Settings(_env_file=None))["verdict"] == "NOT READY"
    assert parse_int_list("4-6,9") == [4, 5, 6, 9]


def test_script_main_prints_report_using_settings(monkeypatch, capsys):
    from scripts import data_readiness

    engine = _engine()
    factory = sessionmaker(bind=engine)
    with factory() as db:
        _fill(db, _days(14))
    monkeypatch.setattr(data_readiness, "SessionLocal", factory)
    monkeypatch.setattr(data_readiness, "get_settings", lambda: SETTINGS)
    data_readiness.main()
    assert "Verdict: READY" in capsys.readouterr().out


def test_excluded_vehicle_types_do_not_count_towards_readiness():
    db = Session(_engine())
    _fill(db, _days(14))
    settings = SETTINGS.model_copy(
        update={"train_excluded_vehicle_types": "1", "ready_required_vehicle_types": "0,3,11"}
    )
    with_metro = compute_readiness(db, SETTINGS)
    without_metro = compute_readiness(db, settings)
    assert 1 in with_metro["events_per_vehicle_type"]
    assert 1 not in without_metro["events_per_vehicle_type"]
    assert without_metro["total_events"] < with_metro["total_events"]
