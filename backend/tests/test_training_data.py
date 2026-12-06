from datetime import UTC, date, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.database import Base
from app.models import DelayEvent
from app.services.delay_store import local_fields
from app.services.training_data import plan_cell_quotas, sample_training_rows

TODAY = date(2026, 1, 10)
# The sampling mechanics are tested over three vehicle types, including type 1, so the
# default exclusion of metro and ferry is switched off here.
ALL_TYPES = Settings(_env_file=None, train_excluded_vehicle_types="")


def test_quotas_respect_cap_total_and_counts():
    counts = {("a",): 5000, ("b",): 3000, ("c",): 10, ("d",): 0}
    quotas = plan_cell_quotas(counts, max_rows=2000, cell_cap=1500)
    assert quotas[("c",)] == 10  # small cell keeps everything
    assert ("d",) not in quotas
    assert all(quotas[cell] <= counts[cell] for cell in quotas)
    assert max(quotas.values()) <= 1500
    assert sum(quotas.values()) <= 2000
    assert quotas[("a",)] == quotas[("b",)] == 995  # the largest level that fits the total


def test_quotas_cap_applies_without_total_pressure():
    quotas = plan_cell_quotas({("a",): 5000, ("b",): 20}, max_rows=10**6, cell_cap=100)
    assert quotas == {("a",): 100, ("b",): 20}


def test_quotas_empty_input():
    assert plan_cell_quotas({}, 100, 10) == {}


def _event(trip, seq, day, vehicle_type, hour, delay=60, occurred=True):
    ts = datetime(day.year, day.month, day.day, hour, 30, tzinfo=UTC)
    local_date, local_hour, weekday = local_fields(ts)
    return DelayEvent(
        service_date=day,
        trip_id=trip,
        stop_sequence=seq,
        route_id="r1",
        stop_id=f"s{seq}",
        vehicle_type=vehicle_type,
        delay_seconds=delay,
        event_timestamp=ts,
        first_observed_at=ts,
        last_observed_at=ts,
        update_count=1,
        occurred=occurred,
        local_date=local_date,
        local_hour=local_hour,
        local_weekday=weekday,
    )


def _db() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = Session(engine)
    for d in range(3):
        day = date(2026, 1, 5 + d)
        for vehicle_type in (0, 1, 3):
            for hour in (6, 9, 14):
                for n in range(6):
                    db.add(_event(f"t{vehicle_type}-{hour}-{n}", n, day, vehicle_type, hour))
    # Rows the sampler must ignore.
    day = date(2026, 1, 5)
    db.add(_event("pred", 1, day, 3, 9, occurred=False))
    db.add(_event("big", 1, day, 3, 9, delay=99999))
    db.add(_event("small", 1, day, 3, 9, delay=-99999))
    db.commit()
    return db


def test_sampler_covers_every_cell_and_ignores_unusable_rows():
    db = _db()
    rows, summary = sample_training_rows(db, ALL_TYPES, TODAY)
    rows = list(rows)
    assert summary["cells"] == 27 and summary["days"] == 3
    assert summary["vehicle_types"] == [0, 1, 3] and len(summary["hours"]) == 3
    assert len(rows) == summary["rows"] == 27 * 6
    assert all(-1800 <= r["delay_seconds"] <= 7200 for r in rows)
    assert all(r["delay_seconds"] == 60 for r in rows)
    assert all(r["observed_at"].tzinfo is not None for r in rows)
    assert all(r["trip_id"] and r["service_date"] for r in rows)


def test_sampler_cell_cap_and_total_bound():
    db = _db()
    settings = ALL_TYPES.model_copy(update={"train_cell_cap": 2, "train_max_rows": 100})
    rows, summary = sample_training_rows(db, settings, TODAY)
    rows = list(rows)
    assert len(rows) == 27 * 2 <= 100
    assert summary["rows"] == len(rows)
    settings = ALL_TYPES.model_copy(update={"train_cell_cap": 1500, "train_max_rows": 27 * 4})
    assert len(list(sample_training_rows(db, settings, TODAY)[0])) == 27 * 4


def test_sampler_is_deterministic():
    db = _db()
    settings = Settings(_env_file=None, train_cell_cap=3)

    def draw():
        return [
            (r["stop_id"], r["observed_at"], r["vehicle_type"])
            for r in sample_training_rows(db, settings, TODAY)[0]
        ]

    assert draw() == draw()


def test_sampler_respects_lookback():
    db = _db()
    settings = Settings(_env_file=None, train_lookback_days=5)
    _, summary = sample_training_rows(db, settings, date(2026, 1, 20))
    assert summary["rows"] == 0


def test_sampler_excludes_configured_vehicle_types_but_keeps_unknown_type():
    db = _db()
    db.add(_event("unknown-type", 1, date(2026, 1, 5), None, 9))
    db.commit()
    settings = Settings(_env_file=None, train_excluded_vehicle_types="1")
    rows, summary = sample_training_rows(db, settings, TODAY)
    rows = list(rows)
    assert 1 not in {r["vehicle_type"] for r in rows}
    assert None in {r["vehicle_type"] for r in rows}  # NOT IN must not drop NULL
    assert summary["excluded_vehicle_types"] == [1]
    assert summary["excluded_rows"] == 3 * 3 * 6  # days x hours x events of vehicle type 1
    assert summary["vehicle_types"] == [0, 3]
    # The default setting excludes metro and ferry.
    assert Settings(_env_file=None).excluded_vehicle_type_set == frozenset({1, 4})
    # An empty setting turns the exclusion off.
    rows, _ = sample_training_rows(db, Settings(_env_file=None, train_excluded_vehicle_types=""), TODAY)
    assert 1 in {r["vehicle_type"] for r in rows}
