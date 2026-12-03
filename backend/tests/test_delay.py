from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.ml import chronological_split, make_features, model_status, train_rows
from app.services.delay import calculate_delay, classify_delay


def test_delay_prefers_explicit_realtime_value():
    assert calculate_delay(17, actual_timestamp=130, scheduled_timestamp=100) == 17


def test_delay_can_use_known_event_and_schedule_times():
    assert calculate_delay(None, actual_timestamp=130, scheduled_timestamp=100) == 30
    assert calculate_delay(None, actual_timestamp=100) is None


def test_delay_thresholds_and_unknown_are_distinct():
    assert classify_delay(None).status == "unknown"
    assert classify_delay(-61).status == "early"
    assert classify_delay(-60).status == "on_time"
    assert classify_delay(60).status == "on_time"
    assert classify_delay(61).status == "delayed"


def test_model_features_use_budapest_local_hour_and_split_is_chronological():
    timestamps = [datetime(2025, 1, 1, hour=i, tzinfo=UTC) for i in range(10)]
    split = chronological_split(timestamps, 0.2)
    assert timestamps[:split][-1] < timestamps[split]
    features = make_features("r1", "s1", 2, datetime(2025, 1, 1, 0, tzinfo=UTC))
    assert features["hour_sin"] != 0  # UTC midnight is 01:00 in Budapest in winter.
    weather_features = make_features(
        "r1", "s1", 2, timestamps[0], {"temperature_c": 3.0, "rain_mm": 0.2}, 3
    )
    assert weather_features["weather_temperature_c"] == 3.0
    assert weather_features["vehicle_type"] == 3


def test_training_saves_only_a_candidate_that_beats_baseline(tmp_path, monkeypatch):
    import app.ml as ml

    monkeypatch.setattr(ml, "MINIMUM_ROWS", 40)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for index in range(80):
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
    report = train_rows(rows, tmp_path)
    assert report["available"] is True
    assert report["metrics"]["model_beats_baseline"] is True
    assert "by_hour" in report["metrics"]
    assert model_status(tmp_path)["available"] is True
