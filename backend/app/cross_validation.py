"""Cross-validated comparison of ExtraTrees, XGBoost and the DNN against per-line baselines.

Protocol of ``run_cv_comparison``:

* k-fold cross-validation (default 4 folds, 1 repetition). Each fold holds out a quarter of
  the rows as the validation fold and trains on the other three quarters.
* ``plain`` folds assign rows at random. ``grouped`` folds keep all rows of one trip (same
  service date and trip id) on the same side, because stops of one trip have strongly
  correlated delays.
* Everything that is fitted is fitted on the training part of the fold only: the stop
  vocabulary, the one-hot encoder, the feature scaler, the model weights and the baselines.
* XGBoost and the DNN stop early on the error measured on the validation fold (XGBoost: MAE
  after each boosting round; DNN: MAE after each epoch, best epoch restored). The validation
  fold therefore also chooses their stopping point. ExtraTrees has no early stopping.
* Baselines: every validation row is predicted with the training mean or the training median
  of its own line (``route_id``); lines without training rows fall back to all training rows.
"""

import logging
import time
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import numpy as np
from scipy import stats
from sklearn.feature_extraction import DictVectorizer
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.model_selection import GroupKFold

from app import ml, ml_candidates

logger = logging.getLogger("app.ml.cv")

MODELS = ("extra_trees", "xgboost", "dnn")
BASELINES = ("line_mean", "line_median")
# One configuration per family: the ones selected on the data of 2026-12-04.
XGB_PARAMS = {"max_depth": 8, "learning_rate": 0.03, "min_child_weight": 20}
DNN_PARAMS = {"hidden": (512, 256, 128), "dropout": 0.3, "lr": 5e-4, "weight_decay": 1e-3}
THRESHOLDS_SECONDS = (30, 60, 120)
QUANTILES = (50, 75, 90, 95, 99)


@dataclass
class Dataset:
    rows: list[dict]
    y: np.ndarray
    vehicle_type: np.ndarray  # -1 when unknown
    hour: np.ndarray  # Budapest-local hour of the event
    route: list[str]
    groups: np.ndarray  # one id per trip (grouped) or per row (plain)
    base_features: list[dict]


def build_dataset(rows, group_by_trip: bool) -> Dataset:
    excluded = ml.excluded_vehicle_types()
    valid = sorted(
        (
            r
            for r in rows
            if r.get("delay_seconds") is not None
            and r.get("observed_at") is not None
            and r.get("vehicle_type") not in excluded
        ),
        key=lambda r: r["observed_at"],
    )
    if group_by_trip:
        keys = [f"{r.get('service_date')}:{r.get('trip_id')}" for r in valid]
        groups = np.unique(keys, return_inverse=True)[1]
    else:
        groups = np.arange(len(valid))
    return Dataset(
        rows=valid,
        y=np.asarray([float(r["delay_seconds"]) for r in valid]),
        vehicle_type=np.asarray(
            [-1 if r.get("vehicle_type") is None else int(r["vehicle_type"]) for r in valid]
        ),
        hour=np.asarray(
            [r["observed_at"].astimezone(ZoneInfo("Europe/Budapest")).hour for r in valid]
        ),
        route=[r.get("route_id") or "unknown" for r in valid],
        groups=groups,
        base_features=[ml._row_features(r, None) for r in valid],
    )


def shares(values: np.ndarray, categories) -> dict:
    """Percentage of ``values`` in each category (keys are strings)."""
    total = max(len(values), 1)
    return {str(c): 100.0 * float((values == c).sum()) / total for c in categories}


def _encode(data: Dataset, train_idx: np.ndarray, val_idx: np.ndarray):
    """One-hot encode a fold. The stop vocabulary and the encoder see the training part only."""
    known = ml._top_stops([data.rows[i] for i in train_idx])

    def vectors(indexes):
        for i in indexes:
            features = dict(data.base_features[i])
            if features["stop_id"] not in known:
                features["stop_id"] = ml._STOP_OTHER
            yield features

    encoder = DictVectorizer(sparse=True, dtype=np.float32)
    x_train = ml._as_int32_csr(encoder.fit_transform(vectors(train_idx)))
    x_val = ml._as_int32_csr(encoder.transform(vectors(val_idx)))
    return x_train, x_val


def _scores(truth: np.ndarray, prediction: np.ndarray) -> dict:
    return {
        "mae_seconds": float(mean_absolute_error(truth, prediction)),
        "rmse_seconds": float(np.sqrt(mean_squared_error(truth, prediction))),
        "r2": float(r2_score(truth, prediction)) if np.var(truth) > 0 else None,
    }


def _paired(differences, n_test: float, n_train: float, confidence: float = 0.95) -> dict:
    """Mean difference with the Nadeau-Bengio corrected resampled t interval.

    Folds share training data, so the naive standard error ``s / sqrt(k)`` is too small.
    The correction replaces ``1/k`` with ``1/k + n_test/n_train``.
    """
    d = np.asarray(differences, dtype=float)
    k = len(d)
    variance = float(d.var(ddof=1)) if k > 1 else 0.0
    se = float(np.sqrt((1 / k + n_test / n_train) * variance)) if k > 1 else 0.0
    t_value = float(stats.t.ppf(0.5 + confidence / 2, k - 1)) if k > 1 else 0.0
    return {
        "mean": float(d.mean()),
        "std": float(np.sqrt(variance)),
        "corrected_standard_error": se,
        "ci95_low": float(d.mean() - t_value * se),
        "ci95_high": float(d.mean() + t_value * se),
        "folds_model_better": int((d > 0).sum()),
        "folds": k,
    }


def _mean_std(values) -> dict:
    v = np.asarray([x for x in values if x is not None], dtype=float)
    return {"mean": float(v.mean()), "std": float(v.std(ddof=1)) if len(v) > 1 else 0.0}


def _error_profile(absolute: np.ndarray) -> dict:
    out = {f"p{q}": float(np.percentile(absolute, q)) for q in QUANTILES}
    out["mean"] = float(absolute.mean())
    for limit in THRESHOLDS_SECONDS:
        out[f"within_{limit}s_percent"] = 100.0 * float((absolute <= limit).mean())
    return out


def _train_model(name: str, x_train, y_train, x_val, y_val, xgb_params, dnn_params, label):
    if name == "extra_trees":
        return ml_candidates.train_extra_trees(x_train, y_train, x_val, y_val)
    if name == "xgboost":
        return ml_candidates.train_xgboost(x_train, y_train, x_val, y_val, xgb_params)
    if name == "dnn":
        return ml_candidates.train_dnn(x_train, y_train, x_val, y_val, dnn_params, label=label)
    raise ValueError(f"Unknown model {name!r}")


def run_cv_comparison(
    data: Dataset,
    n_splits: int = 4,
    n_repeats: int = 1,
    seed: int = 42,
    models=MODELS,
    xgb_params: dict | None = None,
    dnn_params: dict | None = None,
) -> dict:
    xgb_params = xgb_params or XGB_PARAMS
    dnn_params = dnn_params or DNN_PARAMS
    names = (*models, *BASELINES)
    n = len(data.y)
    route = np.asarray(data.route, dtype=object)
    vehicle_types = sorted(set(data.vehicle_type.tolist()))
    oof = {name: np.full((n_repeats, n), np.nan) for name in names}
    folds: list[dict] = []
    curves: dict[str, list] = {"dnn": [], "xgboost": []}
    sums = {
        "train_vehicle": np.zeros(len(vehicle_types)),
        "val_vehicle": np.zeros(len(vehicle_types)),
        "train_hour": np.zeros(24),
        "val_hour": np.zeros(24),
    }
    max_gap = {"vehicle_type": 0.0, "hour": 0.0}
    for repeat in range(n_repeats):
        splitter = GroupKFold(n_splits=n_splits, shuffle=True, random_state=seed + repeat)
        for fold, (train_idx, val_idx) in enumerate(
            splitter.split(np.zeros(n), groups=data.groups)
        ):
            label = f"cv r{repeat + 1}f{fold + 1}"
            x_train, x_val = _encode(data, train_idx, val_idx)
            y_train, y_val = data.y[train_idx], data.y[val_idx]
            mean_pred, median_pred, fallback = ml.line_baselines(
                route[train_idx], y_train, route[val_idx]
            )
            predictions = {"line_mean": mean_pred, "line_median": median_pred}
            extra: dict[str, dict] = {}
            for name in models:
                started = time.perf_counter()
                trained = _train_model(
                    name, x_train, y_train, x_val, y_val, xgb_params, dnn_params, f"{label} {name}"
                )
                predictions[name] = trained.predictor.predict(x_val)
                extra[name] = {**trained.extra, "seconds": round(time.perf_counter() - started, 1)}
                if name in curves:
                    curves[name].append(
                        {"repeat": repeat + 1, "fold": fold + 1, "history": trained.history}
                    )
            for name in names:
                oof[name][repeat, val_idx] = predictions[name]
            folds.append(
                {
                    "repeat": repeat + 1,
                    "fold": fold + 1,
                    "train_rows": len(train_idx),
                    "validation_rows": len(val_idx),
                    "baseline_fallback_rows": int(fallback),
                    "scores": {name: _scores(y_val, predictions[name]) for name in names},
                    "models": extra,
                }
            )
            for key, labels, categories in (
                ("vehicle", data.vehicle_type, vehicle_types),
                ("hour", data.hour, range(24)),
            ):
                a = np.array([100.0 * (labels[train_idx] == c).mean() for c in categories])
                b = np.array([100.0 * (labels[val_idx] == c).mean() for c in categories])
                sums[f"train_{key}"] += a
                sums[f"val_{key}"] += b
                gap_key = "vehicle_type" if key == "vehicle" else "hour"
                max_gap[gap_key] = max(max_gap[gap_key], float(np.abs(a - b).max()))
            logger.info(
                "%s: %s (validation fold %d rows, %d rows with line fallback)",
                label,
                " | ".join(
                    f"{name} {folds[-1]['scores'][name]['mae_seconds']:.1f} s" for name in names
                ),
                len(val_idx),
                fallback,
            )
    count = len(folds)
    n_val = float(np.mean([f["validation_rows"] for f in folds]))
    n_train = float(np.mean([f["train_rows"] for f in folds]))

    def per_fold(name, metric):
        return [f["scores"][name][metric] for f in folds]

    summary = {
        name: {metric: _mean_std(per_fold(name, metric)) for metric in ("mae_seconds", "rmse_seconds", "r2")}
        for name in names
    }
    gains = {
        baseline: {
            name: _paired(
                np.array(per_fold(baseline, "mae_seconds")) - np.array(per_fold(name, "mae_seconds")),
                n_val,
                n_train,
            )
            for name in models
        }
        for baseline in BASELINES
    }
    y = data.y[None, :]
    absolute = {name: np.abs(oof[name] - y) for name in names}

    def breakdown(labels, categories) -> dict:
        out = {}
        for c in categories:
            mask = labels == c
            if not mask.any():
                continue
            out[str(c)] = {
                "rows": int(mask.sum()),
                **{f"{name}_mae_seconds": float(absolute[name][:, mask].mean()) for name in names},
                "dnn_median_abs_error_seconds": float(np.median(absolute["dnn"][:, mask]))
                if "dnn" in models
                else None,
            }
        return out

    return {
        "n_splits": n_splits,
        "n_repeats": n_repeats,
        "folds_total": count,
        "rows": n,
        "models": list(models),
        "configs": {
            "extra_trees": dict(ml_candidates.EXTRA_TREES_PARAMS),
            "xgboost": {
                **xgb_params,
                "objective": "reg:absoluteerror",
                "max_rounds": ml_candidates.XGB_MAX_ROUNDS,
                "early_stopping_rounds": ml_candidates.XGB_EARLY_STOPPING_ROUNDS,
            },
            "dnn": {
                **dnn_params,
                "hidden": list(dnn_params["hidden"]),
                "max_epochs": ml_candidates.DNN_MAX_EPOCHS,
                "patience": ml_candidates.DNN_PATIENCE,
                "batch_size": ml_candidates.DNN_BATCH_SIZE,
            },
        },
        "summary": summary,
        "gain_over_baseline_seconds": gains,
        "true_delay": {
            "mean": float(data.y.mean()),
            "median": float(np.median(data.y)),
            "std": float(data.y.std()),
        },
        "point_errors": {name: _error_profile(absolute[name].ravel()) for name in names},
        "signed_error_mean_seconds": {
            name: float((oof[name] - y).mean()) for name in names
        },
        "by_vehicle_type": breakdown(data.vehicle_type, vehicle_types),
        "by_hour": breakdown(data.hour, range(24)),
        "distribution": {
            "vehicle_types": vehicle_types,
            "train_vehicle_type_percent": dict(
                zip(map(str, vehicle_types), (sums["train_vehicle"] / count).tolist(), strict=True)
            ),
            "validation_vehicle_type_percent": dict(
                zip(map(str, vehicle_types), (sums["val_vehicle"] / count).tolist(), strict=True)
            ),
            "train_hour_percent": dict(
                zip(map(str, range(24)), (sums["train_hour"] / count).tolist(), strict=True)
            ),
            "validation_hour_percent": dict(
                zip(map(str, range(24)), (sums["val_hour"] / count).tolist(), strict=True)
            ),
            "max_gap_vehicle_type_points": max_gap["vehicle_type"],
            "max_gap_hour_points": max_gap["hour"],
            "average_train_rows": n_train,
            "average_validation_rows": n_val,
        },
        "learning_curves": curves,
        "folds": folds,
    }


def whole_sample_distribution(data: Dataset) -> dict:
    vehicle_types = sorted(set(data.vehicle_type.tolist()))
    return {
        "rows": len(data.y),
        "vehicle_type_percent": shares(data.vehicle_type, vehicle_types),
        "hour_percent": shares(data.hour, range(24)),
    }
