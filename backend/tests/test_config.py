import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("postgresql://u:p@host:5432/db", "postgresql+psycopg://u:p@host:5432/db"),
        ("postgres://u:p@host/db", "postgresql+psycopg://u:p@host/db"),
        ("postgresql+psycopg://u:p@host/db", "postgresql+psycopg://u:p@host/db"),
        ("sqlite:///./transit.db", "sqlite:///./transit.db"),
    ],
)
def test_plain_postgres_urls_use_the_psycopg3_driver(given, expected):
    assert Settings(_env_file=None, database_url=given).database_url == expected


def test_cors_origins_are_parsed_from_a_comma_separated_list():
    settings = Settings(
        _env_file=None, cors_origins=" https://bta.vercel.app/ ,http://localhost:5173,, "
    )
    assert settings.cors_origin_list == ["https://bta.vercel.app", "http://localhost:5173"]
    assert Settings(_env_file=None).cors_origin_list == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]


def test_collect_feeds_default_to_both_and_reject_unknown_names():
    assert Settings(_env_file=None).collect_feed_set == {"VehiclePositions.pb", "TripUpdates.pb"}
    only = Settings(_env_file=None, collect_feeds=" VehiclePositions.pb , ")
    assert only.collect_feed_set == {"VehiclePositions.pb"}
    for bad in ("VehiclePositions", "Alerts.pb", " , "):
        with pytest.raises(ValueError, match="COLLECT_FEEDS"):
            Settings(_env_file=None, collect_feeds=bad)


def test_cors_allows_configured_origins_only():
    client = TestClient(app)
    allowed = client.get("/api/v1/health", headers={"Origin": "http://localhost:5173"})
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"
    foreign = client.get("/api/v1/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in foreign.headers
