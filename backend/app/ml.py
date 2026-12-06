"""Chronological delay model training, candidate comparison and prediction."""

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import joblib
import numpy as np
from sklearn.feature_extraction import DictVectorizer
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

from app import ml_candidates
from app.core.config import get_settings

MINIMUM_ROWS = 500
# Bound one-hot stop_id cardinality. The live data has ~5,119 distinct stop_id
# values, which dominate the sparse feature width and the forest's memory. We
# keep only the most frequent stops (by training-sample frequency) and bucket the
# rest as "other", preserving the per-stop modeling intent for the stops that
# actually carry most observations while keeping the matrix small and fast.
MAX_STOP_CARDINALITY = 400
_STOP_OTHER = "other"
# Features are one-hot encoded into a sparse matrix. Three model families are trained
# on the same chronological split (ExtraTrees, XGBoost, a deep neural network). Each
# family is tuned on a validation window and the winner is chosen by its validation MAE.
# The final 20% of the data is a test window that is used only for reporting. The
# baselines predict, for every row, the training mean or median of the row's own line.
MODEL_VERSION = "delay-v6"
TEST_FRACTION = 0.2
VALIDATION_FRACTION = 0.2  # share of the non-test data, i.e. 16% of all rows


class UnsupportedVehicleType(ValueError):
    """The vehicle type has no usable delay data, so no prediction is offered for it."""


def excluded_vehicle_types() -> frozenset[int]:
    """Vehicle types that are never trained on, evaluated on, or predicted."""
    return get_settings().excluded_vehicle_type_set


def line_baselines(train_routes, train_targets, eval_routes):
    """Per-line baselines: the training mean and median of each line's own delays.

    Every evaluation row is predicted with the mean (or median) of the training rows of
    the same ``route_id``; no other line contributes. A line with no training rows falls
    back to the mean (median) of all training rows. Returns
    ``(mean_prediction, median_prediction, fallback_rows)``.
    """
    targets = np.asarray(train_targets, dtype=float)
    by_line: dict[str, list[float]] = {}
    for route, target in zip(train_routes, targets, strict=True):
        by_line.setdefault(route or "unknown", []).append(float(target))
    means = {route: float(np.mean(values)) for route, values in by_line.items()}
    medians = {route: float(np.median(values)) for route, values in by_line.items()}
    overall_mean, overall_median = float(np.mean(targets)), float(np.median(targets))
    keys = [route or "unknown" for route in eval_routes]
    mean_prediction = np.asarray([means.get(key, overall_mean) for key in keys])
    median_prediction = np.asarray([medians.get(key, overall_median) for key in keys])
    fallback_rows = sum(1 for key in keys if key not in means)
    return mean_prediction, median_prediction, fallback_rows


def make_features(
    route_id: str | None,
    stop_id: str | None,
    stop_sequence: int | None,
    timestamp: datetime,
    weather: dict | None = None,
    vehicle_type: int | None = None,
    known_stops: set[str] | None = None,
) -> dict:
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    local = timestamp.astimezone(ZoneInfo("Europe/Budapest"))
    weekday = local.weekday()
    stop_value = stop_id or "unknown"
    # Collapse rare stops to a single "other" bucket so the one-hot width stays
    # bounded. When known_stops is None (e.g. ad hoc feature construction) every
    # stop is kept as-is, preserving the original behaviour.
    if known_stops is not None and stop_value not in known_stops:
        stop_value = _STOP_OTHER
    features = {
        "route_id": route_id or "unknown",
        "stop_id": stop_value,
        "stop_sequence": stop_sequence if stop_sequence is not None else -1,
        "vehicle_type": vehicle_type if vehicle_type is not None else -1,
        "hour_sin": float(np.sin(2 * np.pi * local.hour / 24)),
        "hour_cos": float(np.cos(2 * np.pi * local.hour / 24)),
        "weekday_sin": float(np.sin(2 * np.pi * weekday / 7)),
        "weekday_cos": float(np.cos(2 * np.pi * weekday / 7)),
        "weekend": int(weekday >= 5),
        "month": local.month,
        "peak_hour": int(local.hour in {7, 8, 9, 16, 17, 18}),
        "weather_available": int(bool(weather)),
    }
    if weather:
        for key in (
            "temperature_c",
            "apparent_temperature_c",
            "precipitation_mm",
            "rain_mm",
            "snowfall_cm",
            "wind_speed_kmh",
            "wind_gusts_kmh",
            "humidity_pct",
            "cloud_cover_pct",
            "weather_code",
        ):
            if weather.get(key) is not None:
                features[f"weather_{key}"] = float(weather[key])
    return features


def chronological_split(timestamps: list[datetime], validation_fraction: float = 0.2) -> int:
    if not 0 < validation_fraction < 1:
        raise ValueError("validation_fraction must be between 0 and 1")
    return max(1, min(len(timestamps) - 1, int(len(timestamps) * (1 - validation_fraction))))


def _as_int32_csr(matrix):
    """Return the CSR matrix with 32-bit indices.

    scikit-learn's forest estimators reject sparse matrices whose index arrays
    are int64 ("No support for np.int64 index based sparse matrices"). The
    feature dimensionality is well within int32 range, so narrowing the index
    arrays is safe and keeps the data sparse.
    """
    matrix = matrix.tocsr()
    matrix.indices = matrix.indices.astype(np.int32, copy=False)
    matrix.indptr = matrix.indptr.astype(np.int32, copy=False)
    return matrix


def _row_features(row: dict, known_stops: set[str] | None = None) -> dict:
    return make_features(
        row.get("route_id"),
        row.get("stop_id"),
        row.get("stop_sequence"),
        row["observed_at"],
        row.get("weather"),
        row.get("vehicle_type"),
        known_stops,
    )


def _top_stops(rows: list[dict], limit: int = MAX_STOP_CARDINALITY) -> set[str]:
    """Return the most frequent stop_id values in ``rows`` (up to ``limit``).

    Keeping only the busiest stops bounds the one-hot feature width while
    retaining per-stop signal where most observations are. Rarer stops are
    bucketed as ``_STOP_OTHER`` by :func:`make_features`.
    """
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.get("stop_id") or "unknown"] = counts.get(row.get("stop_id") or "unknown", 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return {stop for stop, _ in ranked[:limit]}


def _metrics(truth, prediction, baseline, median_baseline) -> dict:
    mae = float(mean_absolute_error(truth, prediction))
    baseline_mae = float(mean_absolute_error(truth, baseline))
    return {
        "mae_seconds": mae,
        "rmse_seconds": float(np.sqrt(mean_squared_error(truth, prediction))),
        "r2": float(r2_score(truth, prediction)) if len(truth) > 1 and np.var(truth) > 0 else None,
        "baseline_mae_seconds": baseline_mae,
        "median_baseline_mae_seconds": float(mean_absolute_error(truth, median_baseline)),
        "validation_count": len(truth),
        "model_beats_baseline": mae < baseline_mae,
    }


def _run_candidates(x_train, y_train, x_val, y_val, candidates):
    """Train every candidate configuration; return (kind, label, Trained) tuples."""
    trained = []
    wanted = set(candidates or ("extra_trees", "xgboost", "dnn"))
    if "extra_trees" in wanted:
        trained.append(("extra_trees", "extra_trees", ml_candidates.train_extra_trees(
            x_train, y_train, x_val, y_val)))
    if "xgboost" in wanted:
        for number, params in enumerate(ml_candidates.XGB_GRID, start=1):
            trained.append(("xgboost", f"xgboost-{number}", ml_candidates.train_xgboost(
                x_train, y_train, x_val, y_val, params)))
    if "dnn" in wanted:
        for number, params in enumerate(ml_candidates.DNN_GRID, start=1):
            trained.append(("dnn", f"dnn-{number}", ml_candidates.train_dnn(
                x_train, y_train, x_val, y_val, params, label=f"dnn-{number}")))
    return trained


def train_rows(rows: Iterable[dict], model_dir: str | Path, candidates=None) -> dict:
    excluded = excluded_vehicle_types()
    valid = [
        r
        for r in rows
        if r.get("delay_seconds") is not None
        and r.get("observed_at") is not None
        and r.get("vehicle_type") not in excluded
    ]
    valid.sort(key=lambda row: row["observed_at"])
    if len(valid) < MINIMUM_ROWS:
        return {
            "available": False,
            "reason": f"Need at least {MINIMUM_ROWS} delay observations; found {len(valid)}",
            "sample_count": len(valid),
        }
    target = np.asarray([float(r["delay_seconds"]) for r in valid])
    times = [r["observed_at"] for r in valid]
    test_start = chronological_split(times, TEST_FRACTION)
    val_start = chronological_split(times[:test_start], VALIDATION_FRACTION)
    # Frequent stops come from the training portion only (no peeking at later windows).
    known_stops = _top_stops(valid[:val_start])
    encoder = DictVectorizer(sparse=True, dtype=np.float32)
    x_train = _as_int32_csr(
        encoder.fit_transform(_row_features(r, known_stops) for r in valid[:val_start])
    )
    x_val = _as_int32_csr(
        encoder.transform(_row_features(r, known_stops) for r in valid[val_start:test_start])
    )
    x_test = _as_int32_csr(
        encoder.transform(_row_features(r, known_stops) for r in valid[test_start:])
    )
    y_train, y_val, y_test = target[:val_start], target[val_start:test_start], target[test_start:]
    results = []
    for kind, label, trained in _run_candidates(x_train, y_train, x_val, y_val, candidates):
        val_pred = trained.predictor.predict(x_val)
        test_pred = trained.predictor.predict(x_test)
        results.append(
            {
                "label": label,
                "kind": kind,
                "trained": trained,
                "val_mae": float(mean_absolute_error(y_val, val_pred)),
                "test_pred": test_pred,
            }
        )
    # Best configuration inside each family (by validation MAE), then best family.
    family_best: dict[str, dict] = {}
    for item in results:
        current = family_best.get(item["kind"])
        if current is None or item["val_mae"] < current["val_mae"]:
            family_best[item["kind"]] = item
    winner = min(family_best.values(), key=lambda item: item["val_mae"])

    test_rows = valid[test_start:]
    # Per-line baselines, fitted on the training window only (like the models).
    test_baseline, test_median, fallback_rows = line_baselines(
        [r.get("route_id") for r in valid[:val_start]],
        y_train,
        [r.get("route_id") for r in test_rows],
    )

    def candidate_summary(item: dict) -> dict:
        trained = item["trained"]
        summary = {
            "family": item["kind"],
            "configuration": item["label"],
            "params": trained.params,
            "selected_in_family": family_best[item["kind"]] is item,
            "validation_mae_seconds": item["val_mae"],
            "test_mae_seconds": float(mean_absolute_error(y_test, item["test_pred"])),
            "test_rmse_seconds": float(
                np.sqrt(mean_squared_error(y_test, item["test_pred"]))
            ),
            "training_seconds": round(trained.seconds, 1),
            **trained.extra,
        }
        return summary

    candidate_reports = [candidate_summary(item) for item in results]
    prediction = winner["test_pred"]
    metrics = _metrics(y_test, prediction, test_baseline, test_median)
    metrics["validation_window_rows"] = len(y_val)
    metrics["training_rows"] = len(y_train)
    metrics["beats_median_baseline"] = metrics["mae_seconds"] < metrics["median_baseline_mae_seconds"]
    metrics["baseline"] = "per-line training mean and median"
    metrics["baseline_fallback_rows"] = fallback_rows

    def validation_hour(row: dict) -> str:
        timestamp = row["observed_at"]
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        return str(timestamp.astimezone(ZoneInfo("Europe/Budapest")).hour)

    for dimension, keyer in (
        ("by_route", lambda row: row.get("route_id") or "unknown"),
        ("by_vehicle_type", lambda row: str(row.get("vehicle_type", "unknown"))),
        ("by_hour", validation_hour),
    ):
        grouped: dict[str, list[int]] = {}
        for index, row in enumerate(test_rows):
            grouped.setdefault(keyer(row), []).append(index)
        metrics[dimension] = {
            name: {
                "sample_count": len(indexes),
                "mae_seconds": float(mean_absolute_error(y_test[indexes], prediction[indexes])),
                "baseline_mae_seconds": float(
                    mean_absolute_error(y_test[indexes], test_baseline[indexes])
                ),
                "median_baseline_mae_seconds": float(
                    mean_absolute_error(y_test[indexes], test_median[indexes])
                ),
            }
            for name, indexes in grouped.items()
        }

    destination = Path(model_dir)
    destination.mkdir(parents=True, exist_ok=True)
    _write_histories(destination, results, family_best)
    version = f"{MODEL_VERSION}-{winner['kind'].replace('_', '-')}"
    if not metrics["model_beats_baseline"]:
        return {
            "available": False,
            "reason": "Candidate did not outperform the per-line historical mean baseline",
            "sample_count": len(valid),
            "metrics": metrics,
            "candidates": candidate_reports,
        }
    joblib.dump(
        {
            "model": winner["trained"].predictor,
            "model_type": winner["kind"],
            "encoder": encoder,
            "version": version,
            "known_stops": known_stops,
        },
        destination / "delay_model.joblib",
    )
    report = {
        "available": True,
        "version": version,
        "model_type": winner["kind"],
        "selected_configuration": winner["label"],
        "selection_rule": "lowest validation MAE; test window used for reporting only",
        "trained_at": datetime.now(UTC).isoformat(),
        "sample_count": len(valid),
        "excluded_vehicle_types": sorted(excluded),
        "split": {
            "train": int(val_start),
            "validation": int(test_start - val_start),
            "test": int(len(valid) - test_start),
        },
        "metrics": metrics,
        "candidates": candidate_reports,
    }
    (destination / "evaluation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def _write_histories(destination: Path, results: list[dict], family_best: dict) -> None:
    """Persist per-epoch / per-round train and validation curves of every candidate."""
    histories = {
        item["label"]: item["trained"].history for item in results if item["trained"].history
    }
    (destination / "training_history.json").write_text(
        json.dumps(histories, indent=2), encoding="utf-8"
    )
    dnn = family_best.get("dnn")
    if dnn is not None:
        lines = ["epoch,train_loss,val_loss,train_mae_seconds,val_mae_seconds,lr"]
        lines += [
            f"{h['epoch']},{h['train_loss']:.6f},{h['val_loss']:.6f},"
            f"{h['train_mae_seconds']:.3f},{h['val_mae_seconds']:.3f},{h['lr']:.2e}"
            for h in dnn["trained"].history
        ]
        (destination / "dnn_training_log.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


def model_status(model_dir: str | Path | None = None) -> dict:
    directory = Path(model_dir or get_settings().model_path)
    report_path = directory / "evaluation.json"
    if not report_path.exists():
        return {
            "available": False,
            "reason": "No evaluated model is available yet",
            "observations_required": MINIMUM_ROWS,
        }
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "available": False,
            "reason": "Model evaluation report is unreadable",
            "observations_required": MINIMUM_ROWS,
        }
    if not (directory / "delay_model.joblib").exists() or not report.get("metrics", {}).get(
        "model_beats_baseline"
    ):
        return {
            "available": False,
            "reason": "No validated model artifact is available",
            "observations_required": MINIMUM_ROWS,
        }
    return report


_ARTIFACT_CACHE: dict = {}


def _load_artifact(path: Path) -> dict:
    """Load the model file once and reload it only when the file changes."""
    stamp = path.stat().st_mtime_ns
    cached = _ARTIFACT_CACHE.get(path)
    if cached is None or cached[0] != stamp:
        cached = (stamp, joblib.load(path))
        _ARTIFACT_CACHE[path] = cached
    return cached[1]


def predict(
    route_id: str | None,
    stop_id: str | None,
    stop_sequence: int | None,
    timestamp: datetime,
    weather: dict | None = None,
    vehicle_type: int | None = None,
) -> dict:
    if vehicle_type in excluded_vehicle_types():
        raise UnsupportedVehicleType(
            f"No delay prediction for vehicle type {vehicle_type}: its reported delay is a "
            "constant 0 in the BKK feed, so there is nothing to predict."
        )
    directory = Path(get_settings().model_path)
    status = model_status(directory)
    if not status.get("available"):
        raise RuntimeError(status.get("reason", "No evaluated model is available"))
    artifact = _load_artifact(directory / "delay_model.joblib")
    feature = make_features(
        route_id,
        stop_id,
        stop_sequence,
        timestamp,
        weather,
        vehicle_type,
        artifact.get("known_stops"),
    )
    matrix = _as_int32_csr(artifact["encoder"].transform([feature]))
    value = float(artifact["model"].predict(matrix)[0])
    return {
        "predicted_delay_seconds": value,
        "route_id": route_id,
        "stop_id": stop_id,
        "prediction_for": timestamp.astimezone(UTC),
        "issued_at": datetime.now(UTC),
        "model_version": artifact["version"],
        "model_type": artifact.get("model_type"),
        "weather": weather,
    }
