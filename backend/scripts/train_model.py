import argparse
import json
import logging
import sys
from collections.abc import Iterator
from datetime import UTC

from sqlalchemy import select

from app.core.config import get_settings
from app.database import SessionLocal
from app.ml import train_rows
from app.models import WeatherObservation
from app.services.training_data import sample_training_rows


def _weather_by_hour(db) -> dict:
    weather_by_time = {}
    for weather_row in db.scalars(select(WeatherObservation)).all():
        weather_time = weather_row.observed_at
        if weather_time.tzinfo is None:
            weather_time = weather_time.replace(tzinfo=UTC)
        weather_by_time[weather_time] = weather_row
    return weather_by_time


def _iter_rows(rows: Iterator[dict], weather_by_time: dict) -> Iterator[dict]:
    # Attach the hourly weather to each sampled row; the sampler already provides
    # route, stop, delay, vehicle type and the UTC event time.
    for row in rows:
        observed_at = row["observed_at"]
        wx = weather_by_time.get(observed_at.replace(minute=0, second=0, microsecond=0))
        if wx:
            row["weather"] = {
                "temperature_c": wx.temperature_c,
                "apparent_temperature_c": wx.apparent_temperature_c,
                "precipitation_mm": wx.precipitation_mm,
                "rain_mm": wx.rain_mm,
                "snowfall_cm": wx.snowfall_cm,
                "wind_speed_kmh": wx.wind_speed_kmh,
                "wind_gusts_kmh": wx.wind_gusts_kmh,
                "humidity_pct": wx.humidity_pct,
                "cloud_cover_pct": wx.cloud_cover_pct,
                "weather_code": wx.weather_code,
            }
        yield row


def _print_summary(report: dict) -> None:
    metrics = report.get("metrics", {})
    print(f"\nAvailable: {report.get('available')}  version: {report.get('version')}")
    if report.get("reason"):
        print(f"Reason: {report['reason']}")
    for item in report.get("candidates", []):
        mark = "*" if item.get("selected_in_family") else " "
        print(
            f" {mark} {item['configuration']:<14} val MAE {item['validation_mae_seconds']:7.2f}s"
            f"  test MAE {item['test_mae_seconds']:7.2f}s  ({item['training_seconds']}s)"
        )
    keys = ("mae_seconds", "baseline_mae_seconds", "median_baseline_mae_seconds", "rmse_seconds", "r2")
    print("Winner test metrics:", json.dumps({k: metrics.get(k) for k in keys}, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Train, evaluate and publish the delay model.")
    parser.add_argument(
        "--families",
        default="extra_trees,xgboost,dnn",
        help="Comma-separated model families to train; the best one by validation MAE "
        "is published (default: all three).",
    )
    args = parser.parse_args()
    families = tuple(f.strip() for f in args.families.split(",") if f.strip())
    unknown = set(families) - {"extra_trees", "xgboost", "dnn"}
    if unknown or not families:
        parser.error(f"unknown families: {sorted(unknown)}")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout, force=True
    )
    with SessionLocal() as db:
        rows, summary = sample_training_rows(db, get_settings())
        weather_by_time = _weather_by_hour(db)
        print(
            "Training sample: "
            f"{summary['rows']} rows from {summary['cells']} cells "
            f"({summary['days']} days, vehicle types {summary['vehicle_types']}, "
            f"hours {summary['hours']}); {summary['available_rows']} usable events available"
        )
        _print_summary(
            train_rows(_iter_rows(rows, weather_by_time), get_settings().model_path, families)
        )


if __name__ == "__main__":
    main()
