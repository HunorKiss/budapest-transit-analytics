from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_project_root = Path(__file__).resolve().parents[3]
_env_file = _project_root / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_env_file, extra="ignore")

    app_env: str = "development"
    app_debug: bool = False
    database_url: str = "sqlite:///./transit.db"
    bkk_api_key: str = ""
    bkk_base_url: str = "https://go.bkk.hu/api/query/v1/ws/gtfs-rt/full"
    bkk_poll_interval_seconds: int = Field(default=15, ge=5)
    open_meteo_base_url: str = "https://api.open-meteo.com/v1/forecast"
    open_meteo_archive_url: str = "https://archive-api.open-meteo.com/v1/archive"
    budapest_latitude: float = 47.4979
    budapest_longitude: float = 19.0402
    timezone: str = "Europe/Budapest"
    weather_cache_ttl_seconds: int = 3600
    gtfs_url: str = ""
    retention_days: int = Field(default=90, ge=1)
    delay_threshold_seconds: int = Field(default=60, ge=0)
    log_level: str = "INFO"
    model_path: str = "ml/artifacts"


@lru_cache
def get_settings() -> Settings:
    return Settings()
