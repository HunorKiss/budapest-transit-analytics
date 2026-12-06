from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from sklearn.model_selection import GroupKFold

from app import cross_validation as cv
from app import ml, ml_candidates

DNN = {"hidden": (8,), "dropout": 0.0, "lr": 1e-2, "weight_decay": 0.0}
XGB = {"max_depth": 2, "learning_rate": 0.3, "min_child_weight": 1}


@pytest.fixture(autouse=True)
def tiny_models(monkeypatch):
    monkeypatch.setattr(ml_candidates, "DNN_MAX_EPOCHS", 3)
    monkeypatch.setattr(ml_candidates, "XGB_MAX_ROUNDS", 20)
    monkeypatch.setattr(ml_candidates, "EXTRA_TREES_PARAMS", {"n_estimators": 5, "min_samples_leaf": 2, "max_depth": 4})


def _rows(trips: int = 60, stops: int = 4) -> list[dict]:
    """Delay depends on the local hour and the line, plus a per-trip offset."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rng = np.random.default_rng(0)
    rows = []
    for trip in range(trips):
        offset = float(rng.normal(0, 40))
        route = f"r{trip % 3}"
        for stop in range(stops):
            observed = start + timedelta(hours=trip, minutes=stop)
            hour = observed.astimezone(ZoneInfo("Europe/Budapest")).hour
            rows.append(
                {
                    "service_date": observed.date(),
                    "trip_id": f"t{trip}",
                    "route_id": route,
                    "stop_id": f"s{stop}",
                    "stop_sequence": stop,
                    "vehicle_type": 3 if trip % 2 else 0,
                    "observed_at": observed,
                    "delay_seconds": 10 + hour * 20 + 50 * (trip % 3) + offset,
                }
            )
    return rows


def _run(data, **kwargs):
    return cv.run_cv_comparison(data, xgb_params=XGB, dnn_params=DNN, **kwargs)


def test_grouped_folds_never_split_a_trip():
    data = cv.build_dataset(_rows(), group_by_trip=True)
    n = len(data.y)
    for train, test in GroupKFold(4, shuffle=True, random_state=1).split(
        np.zeros(n), groups=data.groups
    ):
        assert not set(data.groups[train]) & set(data.groups[test])


def test_every_row_is_validated_once_and_all_models_and_baselines_are_scored():
    data = cv.build_dataset(_rows(), group_by_trip=True)
    result = _run(data, n_splits=4, n_repeats=1)
    assert result["folds_total"] == 4
    assert sum(f["validation_rows"] for f in result["folds"]) == len(data.y)
    for fold in result["folds"]:
        assert fold["train_rows"] + fold["validation_rows"] == len(data.y)
        assert set(fold["scores"]) == {"extra_trees", "xgboost", "dnn", "line_mean", "line_median"}
    for name in ("extra_trees", "xgboost", "dnn", "line_mean", "line_median"):
        assert result["summary"][name]["mae_seconds"]["mean"] > 0
        assert result["point_errors"][name]["p50"] >= 0
    assert set(result["gain_over_baseline_seconds"]) == {"line_mean", "line_median"}
    assert len(result["learning_curves"]["dnn"]) == 4


def test_line_baselines_use_only_the_rows_line_from_the_training_part():
    mean, median, fallback = ml.line_baselines(
        ["a", "a", "a", "b"], [10, 20, 90, 1000], ["a", "b", "c"]
    )
    assert mean.tolist() == pytest.approx([40.0, 1000.0, 280.0])  # c: overall training mean
    assert median.tolist() == pytest.approx([20.0, 1000.0, 55.0])  # c: overall training median
    assert fallback == 1


def test_cv_baseline_equals_the_training_fold_line_median(monkeypatch):
    data = cv.build_dataset(_rows(), group_by_trip=True)
    result = _run(data, n_splits=4, n_repeats=1, models=("extra_trees",))
    splits = list(
        GroupKFold(4, shuffle=True, random_state=42).split(np.zeros(len(data.y)), groups=data.groups)
    )
    train, val = splits[0]
    route = np.asarray(data.route, dtype=object)
    expected = []
    for i in val:
        same_line = data.y[train][route[train] == route[i]]
        expected.append(abs(data.y[i] - np.median(same_line)))
    assert result["folds"][0]["scores"]["line_median"]["mae_seconds"] == pytest.approx(
        float(np.mean(expected))
    )


def test_dnn_and_xgboost_stop_early_on_the_validation_fold(monkeypatch):
    data = cv.build_dataset(_rows(), group_by_trip=True)
    seen = {}
    original_dnn, original_xgb = ml_candidates.train_dnn, ml_candidates.train_xgboost

    def spy_dnn(x_train, y_train, x_val, y_val, params, label="dnn"):
        seen.setdefault("dnn", []).append((x_train.shape[0], x_val.shape[0]))
        return original_dnn(x_train, y_train, x_val, y_val, params, label=label)

    def spy_xgb(x_train, y_train, x_val, y_val, params):
        seen.setdefault("xgb", []).append((x_train.shape[0], x_val.shape[0]))
        return original_xgb(x_train, y_train, x_val, y_val, params)

    monkeypatch.setattr(ml_candidates, "train_dnn", spy_dnn)
    monkeypatch.setattr(ml_candidates, "train_xgboost", spy_xgb)
    result = _run(data, n_splits=4, n_repeats=1)
    sizes = [(f["train_rows"], f["validation_rows"]) for f in result["folds"]]
    assert seen["dnn"] == sizes  # the whole training part trains, the validation fold stops
    assert seen["xgb"] == sizes
    for curve in result["learning_curves"]["dnn"]:
        assert 1 <= len(curve["history"]) <= 3
        assert {"train_loss", "val_loss", "train_mae_seconds", "val_mae_seconds"} <= set(
            curve["history"][0]
        )


def test_distribution_shares_sum_to_100():
    data = cv.build_dataset(_rows(), group_by_trip=False)
    result = _run(data, n_splits=4, n_repeats=1, models=("extra_trees",))
    dist = result["distribution"]
    assert sum(dist["train_vehicle_type_percent"].values()) == pytest.approx(100.0)
    assert sum(dist["validation_hour_percent"].values()) == pytest.approx(100.0)


def test_corrected_interval_is_wider_than_the_naive_one():
    differences = [5.0, 7.0, 6.0, 4.0]
    paired = cv._paired(differences, n_test=1.0, n_train=3.0)
    naive_se = float(np.std(differences, ddof=1) / np.sqrt(len(differences)))
    k = len(differences)
    expected = naive_se * float(np.sqrt((1 / k + 1 / 3) / (1 / k)))
    assert paired["corrected_standard_error"] == pytest.approx(expected)
    assert paired["ci95_low"] < paired["mean"] < paired["ci95_high"]
    assert paired["folds_model_better"] == 4
