"""Cross-validate ExtraTrees, XGBoost and the DNN against per-line mean and median baselines.

    python -m scripts.cross_validate --protocol grouped   # 4 folds, trips kept together
    python -m scripts.cross_validate --protocol plain     # 4 folds, rows at random

The training sample is drawn once and cached (``--sample-cache``), so both protocols run on
exactly the same rows; ``--refresh-sample`` draws it again from the database. Results go to
``<MODEL_PATH>/cv_<protocol>.json`` and the DNN learning curves (loss and MAE on the training
part and on the validation fold after every epoch) to ``<MODEL_PATH>/cv_<protocol>_dnn_curves.csv``.
Nothing here changes the published model.
"""

import argparse
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

import joblib

from app import cross_validation as cv
from app.core.config import get_settings
from app.database import SessionLocal
from app.services.training_data import sample_training_rows
from scripts.train_model import _iter_rows, _weather_by_hour


def _load_rows(cache: Path, refresh: bool) -> tuple[list[dict], dict]:
    if cache.exists() and not refresh:
        cached = joblib.load(cache)
        print(f"Using cached sample from {cached['drawn_at']} ({len(cached['rows'])} rows)")
        return cached["rows"], cached["summary"]
    with SessionLocal() as db:
        rows, summary = sample_training_rows(db, get_settings())
        weather = _weather_by_hour(db)
        data = list(_iter_rows(rows, weather))
    drawn_at = datetime.now(UTC).isoformat()
    print(f"Drew {summary['rows']} rows from {summary['cells']} cells ({summary['days']} days)")
    joblib.dump({"rows": data, "summary": summary, "drawn_at": drawn_at}, cache)
    return data, summary


def _write_curves(path: Path, curves: list[dict]) -> None:
    lines = ["repeat,fold,epoch,train_loss,val_loss,train_mae_seconds,val_mae_seconds,lr"]
    for item in curves:
        for h in item["history"]:
            lines.append(
                f"{item['repeat']},{item['fold']},{h['epoch']},{h['train_loss']:.6f},"
                f"{h['val_loss']:.6f},{h['train_mae_seconds']:.3f},{h['val_mae_seconds']:.3f},"
                f"{h['lr']:.2e}"
            )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--protocol", choices=("plain", "grouped"), required=True)
    parser.add_argument("--folds", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--models", default=",".join(cv.MODELS))
    parser.add_argument("--sample-cache", type=Path, default=Path("/tmp/cv_sample.joblib"))
    parser.add_argument("--refresh-sample", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout, force=True
    )
    models = tuple(m.strip() for m in args.models.split(",") if m.strip())
    rows, summary = _load_rows(args.sample_cache, args.refresh_sample)
    data = cv.build_dataset(rows, group_by_trip=args.protocol == "grouped")
    print(
        f"Protocol {args.protocol}: {len(data.y)} rows, {len(set(data.groups.tolist()))} groups, "
        f"{args.folds} folds x {args.repeats} repeat(s), models {models}"
    )
    result = cv.run_cv_comparison(data, args.folds, args.repeats, args.seed, models)
    result["protocol"] = args.protocol
    result["sample_summary"] = summary
    result["whole_sample"] = cv.whole_sample_distribution(data)
    destination = Path(get_settings().model_path)
    destination.mkdir(parents=True, exist_ok=True)
    out = destination / f"cv_{args.protocol}.json"
    out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    if result["learning_curves"]["dnn"]:
        _write_curves(destination / f"cv_{args.protocol}_dnn_curves.csv", result["learning_curves"]["dnn"])
    print(f"Wrote {out}")
    for name, values in result["summary"].items():
        mae = values["mae_seconds"]
        print(f"  {name:<12} MAE {mae['mean']:7.2f} +- {mae['std']:.2f} s")


if __name__ == "__main__":
    main()
