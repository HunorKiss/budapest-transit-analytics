from fastapi.testclient import TestClient

from app.main import app


def test_health_and_empty_prediction_status_are_explicit():
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json()["status"] == "ok"
        response = client.get("/api/v1/predictions/model-status")
        assert response.status_code == 200
        assert response.json()["available"] is False
