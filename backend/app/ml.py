"""Chronological delay model training and prediction."""

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import joblib
import numpy as np
from sklearn.ensemble import ExtraTreesRegressor
from sklearn.feature_extraction import DictVectorizer
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

from app.core.config import get_settings

MINIMUM_ROWS = 500
# Cap the training sample so the model reliably finishes in a few minutes on CPU
# inside a memory-bounded (~7.75 GB) container. The full dataset (~832k rows and
# growing) OOM-kills the estimator; training on the most recent slice keeps the
# sparse matrix and the forest small while staying representative of current
# conditions. The DB stream is already chronological, but we re-sort defensively
# and keep the last MAX_TRAINING_ROWS rows, so the chronological train/validation
# split below is applied AFTER sampling and still has no time leakage.
MAX_TRAINING_ROWS = 150_000
# Bound one-hot stop_id cardinality. The live data has ~5,119 distinct stop_id
# values, which dominate the sparse feature width and the forest's memory. We
# keep only the most frequent stops (by training-sample frequency) and bucket the
# rest as "other", preserving the per-stop modeling intent for the stops that
# actually carry most observations while keeping the matrix small and fast.
MAX_STOP_CARDINALITY = 400
_STOP_OTHER = "other"
# The feature matrix is one-hot encoded into a sparse representation and the
# estimator trains directly on sparse CSR input, so the dense one-hot matrix is
# never materialized. The modeling intent (ExtraTrees over per-route/time/weather
# features plus the top stops, chronological split, baseline-beating publish
# gate) is unchanged; only the sample size, stop cardinality, and forest size are
# reduced so the real training run completes quickly within the VM.
MODEL_VERSION = "delay-extra-trees-v3-sampled"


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


def train_rows(rows: Iterable[dict], model_dir: str | Path) -> dict:
    valid = [
        r for r in rows if r.get("delay_seconds") is not None and r.get("observed_at") is not None
    ]
    valid.sort(key=lambda row: row["observed_at"])
    if len(valid) < MINIMUM_ROWS:
        return {
            "available": False,
            "reason": f"Need at least {MINIMUM_ROWS} delay observations; found {len(valid)}",
            "sample_count": len(valid),
        }

    # Cap the sample to the most recent MAX_TRAINING_ROWS rows. ``valid`` is
    # chronologically sorted, so slicing the tail keeps the latest, time-ordered
    # observations; the chronological split below is applied AFTER this sampling,
    # preserving the no-leakage guarantee.
    if len(valid) > MAX_TRAINING_ROWS:
        valid = valid[-MAX_TRAINING_ROWS:]

    target = np.asarray([float(r["delay_seconds"]) for r in valid])
    split = chronological_split([r["observed_at"] for r in valid])
    # Determine the frequent stops from the TRAINING portion only (no peeking at
    # the validation tail), then bucket rarer stops as "other" to bound width.
    known_stops = _top_stops(valid[:split])
    # Encode to a sparse one-hot representation so the high-cardinality
    # route_id/stop_id columns never explode into a dense matrix. The estimator
    # below trains directly on the resulting CSR matrix without densifying.
    encoder = DictVectorizer(sparse=True, dtype=np.float32)
    matrix = _as_int32_csr(
        encoder.fit_transform(_row_features(r, known_stops) for r in valid[:split])
    )
    valid_matrix = _as_int32_csr(
        encoder.transform(_row_features(r, known_stops) for r in valid[split:])
    )
    train_y, valid_y = target[:split], target[split:]

    baseline_value = float(np.mean(train_y))
    baseline = np.full_like(valid_y, baseline_value)
    # A small, shallow forest keeps peak memory low and training to a few minutes
    # on CPU. n_jobs=1 keeps peak memory bounded: parallel workers would each
    # hold a copy of the sparse training matrix, multiplying memory use.
    model = ExtraTreesRegressor(
        n_estimators=80,
        min_samples_leaf=10,
        max_depth=18,
        max_features="sqrt",
        random_state=42,
        n_jobs=1,
    )
    model.fit(matrix, train_y)
    prediction = model.predict(valid_matrix)
    baseline_mae = float(mean_absolute_error(valid_y, baseline))
    model_mae = float(mean_absolute_error(valid_y, prediction))
    metrics = {
        "mae_seconds": model_mae,
        "rmse_seconds": float(np.sqrt(mean_squared_error(valid_y, prediction))),
        "r2": float(r2_score(valid_y, prediction))
        if len(valid_y) > 1 and np.var(valid_y) > 0
        else None,
        "baseline_mae_seconds": baseline_mae,
        "validation_count": len(valid_y),
        "model_beats_baseline": model_mae < baseline_mae,
    }
    validation_rows = valid[split:]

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
        for index, row in enumerate(validation_rows):
            grouped.setdefault(keyer(row), []).append(index)
        metrics[dimension] = {
            name: {
                "sample_count": len(indexes),
                "mae_seconds": float(mean_absolute_error(valid_y[indexes], prediction[indexes])),
                "baseline_mae_seconds": float(
                    mean_absolute_error(valid_y[indexes], baseline[indexes])
                ),
            }
            for name, indexes in grouped.items()
        }
    if not metrics["model_beats_baseline"]:
        return {
            "available": False,
            "reason": "Candidate did not outperform the historical mean baseline",
            "sample_count": len(valid),
            "metrics": metrics,
        }

    destination = Path(model_dir)
    destination.mkdir(parents=True, exist_ok=True)
    joblib.dump(
        {
            "model": model,
            "encoder": encoder,
            "version": MODEL_VERSION,
            "known_stops": known_stops,
        },
        destination / "delay_model.joblib",
    )
    report = {
        "available": True,
        "version": MODEL_VERSION,
        "trained_at": datetime.now(UTC).isoformat(),
        "sample_count": len(valid),
        "metrics": metrics,
    }
    (destination / "evaluation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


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


def predict(
    route_id: str | None,
    stop_id: str | None,
    stop_sequence: int | None,
    timestamp: datetime,
    weather: dict | None = None,
    vehicle_type: int | None = None,
) -> dict:
    directory = Path(get_settings().model_path)
    status = model_status(directory)
    if not status.get("available"):
        raise RuntimeError(status.get("reason", "No evaluated model is available"))
    artifact = joblib.load(directory / "delay_model.joblib")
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
        "weather": weather,
    }
