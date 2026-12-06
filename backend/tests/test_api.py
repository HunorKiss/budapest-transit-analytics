from fastapi.testclient import TestClient

from app.main import app


def test_health_and_empty_prediction_status_are_explicit():
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json()["status"] == "ok"
        response = client.get("/api/v1/predictions/model-status")
        assert response.status_code == 200
        assert response.json()["available"] is False


def _client_with_events():
    from datetime import UTC, datetime

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app.database import Base, get_db
    from app.models import DelayEvent
    from app.services.delay_store import local_fields, refresh_rollup

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    when = datetime.now(UTC)
    local_date, local_hour, local_weekday = local_fields(when)
    with Session(engine) as db:
        for i, delay in enumerate((10, 20, 500)):
            db.add(
                DelayEvent(
                    service_date=local_date,
                    trip_id=f"t{i}",
                    stop_sequence=1,
                    route_id="r1",
                    stop_id="s1",
                    vehicle_type=3,
                    delay_seconds=delay,
                    event_timestamp=when,
                    first_observed_at=when,
                    last_observed_at=when,
                    update_count=1,
                    occurred=True,
                    local_date=local_date,
                    local_hour=local_hour,
                    local_weekday=local_weekday,
                )
            )
        db.commit()
        refresh_rollup(db, local_date)

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = override
    return TestClient(app)


def test_analytics_endpoints_keep_their_json_keys():
    client = _client_with_events()
    try:
        overview = client.get("/api/v1/analytics/overview")
        assert overview.status_code == 200
        assert set(overview.json()) == {
            "tracked_vehicles",
            "average_delay_seconds",
            "median_delay_seconds",
            "delayed_percent",
            "observations",
            "last_vehicle_update",
            "realtime_stale",
        }
        assert overview.json()["observations"] == 3
        assert overview.json()["median_delay_seconds"] == 20

        by_hour = client.get("/api/v1/analytics/delays/by-hour?aggregation=median")
        assert by_hour.status_code == 200
        row = by_hour.json()[0]
        assert set(row) == {
            "hour",
            "average_delay_seconds",
            "median_delay_seconds",
            "max_delay_seconds",
            "sample_count",
            "on_time_percent",
            "delayed_percent",
            "aggregation",
            "value_seconds",
        }
        assert row["value_seconds"] == 20

        delays = client.get("/api/v1/analytics/delays?limit=5")
        assert delays.status_code == 200
        assert len(delays.json()) == 3
        assert set(delays.json()[0]) == {
            "trip_id",
            "route_id",
            "stop_id",
            "delay_seconds",
            "observed_at",
        }

        status = client.get("/api/v1/predictions/model-status")
        assert status.status_code == 200
        assert status.json()["collected_observations"] == 3
    finally:
        app.dependency_overrides.clear()


def test_prediction_for_excluded_vehicle_type_is_a_clear_422(monkeypatch):
    import app.api as api_module
    from app.models import Route

    client = _client_with_events()
    try:
        override = app.dependency_overrides[api_module.get_db]
        session = next(override())
        session.add(Route(route_id="5100", route_type=1))
        session.commit()
        monkeypatch.setattr(api_module, "read_model_status", lambda: {"available": True})
        response = client.get("/api/v1/predictions/delay?route_id=5100")
        assert response.status_code == 422
        assert "constant 0" in response.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_prediction_without_weather_when_the_forecast_is_unavailable(monkeypatch, caplog):
    import httpx

    import app.api as api_module

    class FailingWeather:
        async def current(self):
            raise httpx.ConnectTimeout("timed out")

    seen = {}

    def fake_predict(route_id, stop_id, stop_sequence, at, weather, vehicle_type):
        seen["weather"] = weather
        return {"predicted_delay_seconds": 42.0, "route_id": route_id, "weather": weather}

    client = _client_with_events()
    try:
        monkeypatch.setattr(api_module, "read_model_status", lambda: {"available": True})
        monkeypatch.setattr(api_module, "WeatherClient", FailingWeather)
        monkeypatch.setattr(api_module, "predict_delay", fake_predict)
        with caplog.at_level("WARNING", logger="app.api"):
            response = client.get("/api/v1/predictions/delay?route_id=r1")
        assert response.status_code == 200
        assert response.json()["predicted_delay_seconds"] == 42.0
        assert seen == {"weather": None}
        assert "ConnectTimeout" in caplog.text

        weather = client.get("/api/v1/weather/current")
        assert weather.status_code == 503
    finally:
        app.dependency_overrides.clear()
