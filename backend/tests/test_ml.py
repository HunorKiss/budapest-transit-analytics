import random
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest

import app.ml as ml
from app.ml import chronological_split, make_features, model_status, predict, train_rows


def _learnable_rows(count: int, start: datetime | None = None) -> list[dict]:
    """Rows whose delay depends on the local hour, so a model can beat the mean."""
    start = start or datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for index in range(count):
        observed = start + timedelta(hours=index)
        local_hour = observed.astimezone(ZoneInfo("Europe/Budapest")).hour
        rows.append(
            {
                "route_id": "r1",
                "stop_id": "s1",
                "stop_sequence": 2,
                "vehicle_type": 3,
                "observed_at": observed,
                "delay_seconds": local_hour * 90 + 10,
            }
        )
    return rows


def test_minimum_rows_gate_reports_sample_count(tmp_path):
    rows = _learnable_rows(10)
    report = train_rows(rows, tmp_path)
    assert report["available"] is False
    assert "500" in report["reason"]
    assert report["sample_count"] == 10
    assert not (tmp_path / "delay_model.joblib").exists()
    assert not (tmp_path / "evaluation.json").exists()


def test_chronological_split_reserves_latest_fraction_without_shuffle():
    timestamps = [datetime(2025, 1, 1, hour=i, tzinfo=UTC) for i in range(10)]
    split = chronological_split(timestamps, 0.2)
    assert split == 8
    assert timestamps[:split][-1] < timestamps[split]


def test_training_accepts_a_streaming_iterable(tmp_path, monkeypatch):
    monkeypatch.setattr(ml, "MINIMUM_ROWS", 40)
    rows = _learnable_rows(80)
    report = train_rows(iter(rows), tmp_path)
    assert report["available"] is True
    assert report["metrics"]["model_beats_baseline"] is True


def test_training_saves_a_candidate_that_beats_baseline(tmp_path, monkeypatch):
    monkeypatch.setattr(ml, "MINIMUM_ROWS", 40)
    report = train_rows(_learnable_rows(80), tmp_path)
    assert report["available"] is True
    assert report["metrics"]["model_beats_baseline"] is True
    assert report["version"] == ml.MODEL_VERSION
    for key in ("mae_seconds", "rmse_seconds", "r2", "baseline_mae_seconds", "validation_count"):
        assert key in report["metrics"]
    for dimension in ("by_route", "by_vehicle_type", "by_hour"):
        assert dimension in report["metrics"]
    assert (tmp_path / "delay_model.joblib").exists()
    assert (tmp_path / "evaluation.json").exists()
    assert model_status(tmp_path)["available"] is True


def test_training_does_not_save_when_candidate_fails_baseline(tmp_path, monkeypatch):
    monkeypatch.setattr(ml, "MINIMUM_ROWS", 40)
    # Constant target: the mean baseline is already optimal, so the candidate
    # cannot beat it and no artifact must be written.
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = [
        {
            "route_id": "r1",
            "stop_id": "s1",
            "stop_sequence": 2,
            "vehicle_type": 3,
            "observed_at": start + timedelta(hours=index),
            "delay_seconds": 42,
        }
        for index in range(80)
    ]
    report = train_rows(rows, tmp_path)
    assert report["available"] is False
    assert "baseline" in report["reason"].lower()
    assert "metrics" in report
    assert not (tmp_path / "delay_model.joblib").exists()
    assert not (tmp_path / "evaluation.json").exists()


def test_predict_round_trips_with_saved_sparse_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr(ml, "MINIMUM_ROWS", 40)
    report = train_rows(_learnable_rows(80), tmp_path)
    assert report["available"] is True

    settings = ml.get_settings()
    monkeypatch.setattr(settings, "model_path", str(tmp_path))

    prediction = predict(
        "r1",
        "s1",
        2,
        datetime(2026, 2, 1, 8, tzinfo=UTC),
        None,
        3,
    )
    assert isinstance(prediction["predicted_delay_seconds"], float)
    assert prediction["model_version"] == ml.MODEL_VERSION
    assert prediction["route_id"] == "r1"
    assert prediction["stop_id"] == "s1"


def test_make_features_uses_budapest_local_time():
    features = make_features("r1", "s1", 2, datetime(2025, 1, 1, 0, tzinfo=UTC))
    assert features["hour_sin"] != 0  # UTC midnight is 01:00 in Budapest in winter.
    weather_features = make_features(
        "r1", "s1", 2, datetime(2025, 7, 1, 0, tzinfo=UTC), {"temperature_c": 20.0}, 3
    )
    assert weather_features["weather_temperature_c"] == 20.0
    assert weather_features["vehicle_type"] == 3


def test_chronological_split_rejects_invalid_fraction():
    with pytest.raises(ValueError):
        chronological_split([datetime(2025, 1, 1, tzinfo=UTC)], 0)


def test_training_uses_every_row_without_a_recency_slice(tmp_path, monkeypatch):
    monkeypatch.setattr(ml, "MINIMUM_ROWS", 40)
    assert not hasattr(ml, "MAX_TRAINING_ROWS")
    report = train_rows(_learnable_rows(200), tmp_path)
    assert report["available"] is True
    assert report["sample_count"] == 200


def test_split_happens_after_sampling_and_validation_is_later(tmp_path, monkeypatch):
    monkeypatch.setattr(ml, "MINIMUM_ROWS", 40)
    rows = _learnable_rows(100)
    random.Random(1).shuffle(rows)  # sampler output is not chronological
    seen: list[datetime] = []
    original = ml._row_features

    def spy(row, known_stops=None):
        seen.append(row["observed_at"])
        return original(row, known_stops)

    monkeypatch.setattr(ml, "_row_features", spy)
    report = train_rows(rows, tmp_path)
    assert report["available"] is True
    validation_count = report["metrics"]["validation_count"]
    train_times, validation_times = seen[:-validation_count], seen[-validation_count:]
    assert len(train_times) + len(validation_times) == 100
    assert max(train_times) < min(validation_times)


def test_median_baseline_matches_training_median_mae(tmp_path, monkeypatch):
    monkeypatch.setattr(ml, "MINIMUM_ROWS", 40)
    rows = _learnable_rows(100)
    report = train_rows(rows, tmp_path)
    delays = [r["delay_seconds"] for r in sorted(rows, key=lambda r: r["observed_at"])]
    split = chronological_split(delays)
    median = float(np.median(delays[:split]))
    expected = float(np.mean([abs(d - median) for d in delays[split:]]))
    assert report["metrics"]["median_baseline_mae_seconds"] == pytest.approx(expected)
    assert ml.MODEL_VERSION == "delay-extra-trees-v4-stratified"


def test_stop_cardinality_bucketing_round_trips(tmp_path, monkeypatch):
    monkeypatch.setattr(ml, "MINIMUM_ROWS", 40)
    monkeypatch.setattr(ml, "MAX_STOP_CARDINALITY", 2)
    # Many distinct, rare stop_id values: all but the top few collapse to "other",
    # and predict() for an unseen stop must still round-trip via the bucket.
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for index in range(120):
        observed = start + timedelta(hours=index)
        local_hour = observed.astimezone(ZoneInfo("Europe/Budapest")).hour
        rows.append(
            {
                "route_id": "r1",
                "stop_id": f"s{index}",
                "stop_sequence": 2,
                "vehicle_type": 3,
                "observed_at": observed,
                "delay_seconds": local_hour * 90 + 10,
            }
        )
    report = train_rows(rows, tmp_path)
    assert report["available"] is True

    settings = ml.get_settings()
    monkeypatch.setattr(settings, "model_path", str(tmp_path))
    prediction = predict(
        "r1",
        "never-seen-stop",
        2,
        datetime(2026, 3, 1, 8, tzinfo=UTC),
        None,
        3,
    )
    assert isinstance(prediction["predicted_delay_seconds"], float)


def test_make_features_buckets_unknown_stop_against_known_set():
    features = make_features(
        "r1", "rare-stop", 2, datetime(2025, 1, 1, tzinfo=UTC), known_stops={"s1", "s2"}
    )
    assert features["stop_id"] == ml._STOP_OTHER
    kept = make_features(
        "r1", "s1", 2, datetime(2025, 1, 1, tzinfo=UTC), known_stops={"s1", "s2"}
    )
    assert kept["stop_id"] == "s1"
