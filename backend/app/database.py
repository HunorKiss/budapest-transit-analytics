from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import get_settings

_LOCAL_TZ = ZoneInfo("Europe/Budapest")


class Base(DeclarativeBase):
    pass


class _Median:
    """SQLite aggregate matching statistics.median (mean of the two middle values)."""

    def __init__(self) -> None:
        self._values: list[float] = []

    def step(self, value) -> None:
        if value is not None:
            self._values.append(value)

    def finalize(self):
        if not self._values:
            return None
        ordered = sorted(self._values)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[mid]
        return (ordered[mid - 1] + ordered[mid]) / 2


def _parse_utc(raw) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        value = raw
    else:
        value = datetime.fromisoformat(str(raw))
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(_LOCAL_TZ)


def _local_hour(raw) -> int | None:
    local = _parse_utc(raw)
    return None if local is None else local.hour


def _local_weekday(raw) -> int | None:
    local = _parse_utc(raw)
    return None if local is None else local.weekday()


def _local_date(raw) -> str | None:
    local = _parse_utc(raw)
    return None if local is None else local.date().isoformat()


@event.listens_for(Engine, "connect")
def _register_sqlite_functions(dbapi_connection, _connection_record) -> None:
    """Teach SQLite the Budapest-local and median helpers the analytics SQL needs.

    PostgreSQL does this natively (AT TIME ZONE, percentile_cont); SQLite (used in
    local dev and tests) has neither, so register correct per-row/zoneinfo-backed
    equivalents. The aggregation/grouping still happens inside the database, so the
    full delay_observations table is never materialized in application memory.
    """
    if not hasattr(dbapi_connection, "create_function"):
        return
    try:
        dbapi_connection.create_function("budapest_hour", 1, _local_hour, deterministic=True)
        dbapi_connection.create_function("budapest_weekday", 1, _local_weekday, deterministic=True)
        dbapi_connection.create_function("budapest_date", 1, _local_date, deterministic=True)
        dbapi_connection.create_aggregate("median", 1, _Median)
    except TypeError:
        # Older sqlite3 builds without the deterministic kwarg.
        dbapi_connection.create_function("budapest_hour", 1, _local_hour)
        dbapi_connection.create_function("budapest_weekday", 1, _local_weekday)
        dbapi_connection.create_function("budapest_date", 1, _local_date)
        dbapi_connection.create_aggregate("median", 1, _Median)


def make_engine(url: str | None = None):
    db_url = url or get_settings().database_url
    options = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    return create_engine(db_url, connect_args=options, pool_pre_ping=True)


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
