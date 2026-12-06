from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_project_root = Path(__file__).resolve().parents[3]
_env_file = _project_root / ".env"

# Realtime feeds the collector can store (BKK Alerts are not persisted).
COLLECTABLE_FEEDS = ("VehiclePositions.pb", "TripUpdates.pb")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_env_file, extra="ignore")

    app_env: str = "development"
    app_debug: bool = False
    database_url: str = "sqlite:///./transit.db"
    # Comma-separated browser origins allowed by CORS (GET only), e.g. the Vercel domain.
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    bkk_api_key: str = ""
    bkk_base_url: str = "https://go.bkk.hu/api/query/v1/ws/gtfs-rt/full"
    bkk_poll_interval_seconds: int = Field(default=15, ge=5)
    # Feeds the collector downloads each cycle. "VehiclePositions.pb" alone gives a light,
    # positions-only collector that needs no static schedule (no delays are computed).
    collect_feeds: str = "VehiclePositions.pb,TripUpdates.pb"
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
    delay_min_seconds: int = -1800
    delay_max_seconds: int = 7200
    event_retention_days: int = Field(default=30, ge=1)
    rollup_retention_days: int = Field(default=365, ge=1)
    vehicle_position_retention_hours: int = Field(default=2, ge=1)
    partition_ahead_days: int = Field(default=3, ge=0)
    occurred_grace_seconds: int = Field(default=300, ge=0)
    housekeeping_interval_seconds: int = Field(default=600, ge=1)
    upsert_chunk_size: int = Field(default=2000, ge=1)
    sampling_rates: str = "1:1.0,0:1.0,2:1.0,109:1.0,4:1.0,11:0.5,3:0.15"
    sampling_default_rate: float = Field(default=0.1, ge=0, le=1)
    sampling_cell_daily_cap: int = Field(default=8000, ge=1)
    train_max_rows: int = Field(default=150000, ge=1)
    train_cell_cap: int = Field(default=1500, ge=1)
    train_lookback_days: int | None = Field(default=None, ge=1)
    # Vehicle types whose reported delay carries no information (metro and ferry are a
    # constant 0 in the BKK feed). They are kept in the database but never trained on,
    # evaluated on, or predicted.
    train_excluded_vehicle_types: str = "1,4"
    ready_min_events_per_day: int = Field(default=5000, ge=0)
    ready_min_days: int = Field(default=14, ge=0)
    ready_min_weekday_days: int = Field(default=8, ge=0)
    ready_min_weekend_days: int = Field(default=4, ge=0)
    ready_min_events: int = Field(default=200000, ge=0)
    ready_required_vehicle_types: str = "0,3,11"
    ready_min_events_per_type: int = Field(default=5000, ge=0)
    ready_required_hours: str = "4-23"
    ready_min_events_per_hour: int = Field(default=3000, ge=0)

    @field_validator("database_url")
    @classmethod
    def _use_psycopg_driver(cls, value: str) -> str:
        """Point plain PostgreSQL URLs (as hosting providers issue them) at psycopg 3.

        SQLAlchemy maps ``postgresql://`` and ``postgres://`` to psycopg2, which is not
        installed; the project uses psycopg 3 (``postgresql+psycopg://``).
        """
        for prefix in ("postgresql://", "postgres://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value[len(prefix) :]
        return value

    @field_validator("collect_feeds")
    @classmethod
    def _known_collect_feeds(cls, value: str) -> str:
        """Fail at start-up on a typo instead of silently collecting nothing."""
        feeds = [part.strip() for part in value.split(",") if part.strip()]
        unknown = [feed for feed in feeds if feed not in COLLECTABLE_FEEDS]
        if not feeds or unknown:
            raise ValueError(
                f"COLLECT_FEEDS must list one or more of {', '.join(COLLECTABLE_FEEDS)}"
            )
        return ",".join(feeds)

    @property
    def collect_feed_set(self) -> frozenset[str]:
        return frozenset(self.collect_feeds.split(","))

    @property
    def cors_origin_list(self) -> list[str]:
        """Parse CORS_ORIGINS into origins; a trailing slash is dropped (browsers send none)."""
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]

    @property
    def excluded_vehicle_type_set(self) -> frozenset[int]:
        """Parse TRAIN_EXCLUDED_VEHICLE_TYPES ("1,4") into a set of route types."""
        try:
            return frozenset(
                int(part) for part in self.train_excluded_vehicle_types.split(",") if part.strip()
            )
        except ValueError:
            raise ValueError(
                f"Invalid TRAIN_EXCLUDED_VEHICLE_TYPES: {self.train_excluded_vehicle_types!r}"
            ) from None

    @property
    def sampling_rate_map(self) -> dict[int, float]:
        """Parse SAMPLING_RATES ("type:rate,...") into {route_type: keep rate}."""
        rates: dict[int, float] = {}
        for part in self.sampling_rates.split(","):
            part = part.strip()
            if not part:
                continue
            key, sep, value = part.partition(":")
            try:
                if not sep:
                    raise ValueError
                route_type, rate = int(key), float(value)
            except ValueError:
                raise ValueError(f"Invalid SAMPLING_RATES entry: {part!r}") from None
            if not 0.0 <= rate <= 1.0:
                raise ValueError(f"SAMPLING_RATES rate out of range [0, 1]: {part!r}")
            rates[route_type] = rate
        return rates

    @property
    def event_lookback_days(self) -> int:
        return self.train_lookback_days or self.event_retention_days


@lru_cache
def get_settings() -> Settings:
    return Settings()
