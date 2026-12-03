from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command
from app.core.config import get_settings

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def alembic_config(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'migration.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    # No ini file: loading alembic.ini would reconfigure logging for the whole test run.
    config = Config()
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    yield config, url
    get_settings.cache_clear()


def test_fresh_database_upgrades_to_head(alembic_config):
    config, url = alembic_config
    command.upgrade(config, "head")
    inspector = inspect(create_engine(url))
    tables = set(inspector.get_table_names())
    assert {"delay_events", "delay_rollup_hourly", "vehicle_positions"} <= tables
    assert "delay_observations" not in tables
    assert "delay_observations_legacy" not in tables
    pk = inspector.get_pk_constraint("delay_events")["constrained_columns"]
    assert pk == ["service_date", "trip_id", "stop_sequence"]


def test_populated_legacy_table_is_renamed_with_rows_preserved(alembic_config):
    config, url = alembic_config
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE delay_observations (id INTEGER PRIMARY KEY, trip_id VARCHAR(120), "
                "delay_seconds INTEGER, observed_at DATETIME, event_timestamp DATETIME, "
                "scheduled_timestamp DATETIME)"
            )
        )
        for i in range(3):
            conn.execute(
                text("INSERT INTO delay_observations (trip_id, delay_seconds) VALUES (:t, :d)"),
                {"t": f"t{i}", "d": i * 10},
            )
    command.stamp(config, "0002_delay_event_times")
    command.upgrade(config, "head")
    tables = set(inspect(engine).get_table_names())
    assert "delay_observations" not in tables
    assert {"delay_observations_legacy", "delay_events", "delay_rollup_hourly"} <= tables
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM delay_observations_legacy")).scalar() == 3


def test_downgrade_keeps_legacy_rows(alembic_config):
    config, url = alembic_config
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE delay_observations (id INTEGER PRIMARY KEY, trip_id TEXT)"))
        conn.execute(text("INSERT INTO delay_observations (trip_id) VALUES ('t1')"))
    command.stamp(config, "0002_delay_event_times")
    command.upgrade(config, "head")
    command.downgrade(config, "0002_delay_event_times")
    tables = set(inspect(engine).get_table_names())
    assert "delay_events" not in tables
    assert "delay_observations" in tables
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM delay_observations")).scalar() == 1


def test_head_upgrade_twice_is_a_noop(alembic_config):
    config, _ = alembic_config
    command.upgrade(config, "head")
    command.upgrade(config, "head")
