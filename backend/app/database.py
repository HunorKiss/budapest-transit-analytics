from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import get_settings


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


@event.listens_for(Engine, "connect")
def _register_sqlite_functions(dbapi_connection, _connection_record) -> None:
    """Register the median aggregate the analytics SQL needs on SQLite.

    PostgreSQL has percentile_cont natively; SQLite (used in local dev and tests) has no
    median, so register one. Aggregation still happens inside the database.
    """
    if hasattr(dbapi_connection, "create_aggregate"):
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
