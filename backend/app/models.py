from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Route(Base):
    __tablename__ = "routes"
    route_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    short_name: Mapped[str | None] = mapped_column(String(80))
    long_name: Mapped[str | None] = mapped_column(String(200))
    route_type: Mapped[int | None] = mapped_column(Integer)


class Stop(Base):
    __tablename__ = "stops"
    stop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(200))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)


class Trip(Base):
    __tablename__ = "trips"
    trip_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    route_id: Mapped[str | None] = mapped_column(String(100))
    service_id: Mapped[str | None] = mapped_column(String(100))
    headsign: Mapped[str | None] = mapped_column(String(200))


class StopTime(Base):
    __tablename__ = "stop_times"
    __table_args__ = (UniqueConstraint("trip_id", "stop_sequence", name="uq_trip_stop_sequence"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    trip_id: Mapped[str] = mapped_column(String(120), index=True)
    stop_id: Mapped[str] = mapped_column(String(100), index=True)
    stop_sequence: Mapped[int] = mapped_column(Integer)
    arrival_seconds: Mapped[int | None] = mapped_column(Integer)
    departure_seconds: Mapped[int | None] = mapped_column(Integer)


class CalendarService(Base):
    __tablename__ = "calendar_services"
    service_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    monday: Mapped[bool] = mapped_column(default=False)
    tuesday: Mapped[bool] = mapped_column(default=False)
    wednesday: Mapped[bool] = mapped_column(default=False)
    thursday: Mapped[bool] = mapped_column(default=False)
    friday: Mapped[bool] = mapped_column(default=False)
    saturday: Mapped[bool] = mapped_column(default=False)
    sunday: Mapped[bool] = mapped_column(default=False)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)


class CalendarException(Base):
    __tablename__ = "calendar_exceptions"
    __table_args__ = (UniqueConstraint("service_id", "service_date", name="uq_service_exception"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    service_id: Mapped[str] = mapped_column(String(100), index=True)
    service_date: Mapped[date] = mapped_column(Date)
    exception_type: Mapped[int] = mapped_column(Integer)


class VehiclePosition(Base):
    __tablename__ = "vehicle_positions"
    __table_args__ = (
        UniqueConstraint("vehicle_id", "observed_at", name="uq_vehicle_observation"),
        Index("ix_vehicle_positions_observed_at", "observed_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    vehicle_id: Mapped[str] = mapped_column(String(120))
    trip_id: Mapped[str | None] = mapped_column(String(120))
    route_id: Mapped[str | None] = mapped_column(String(100))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    bearing: Mapped[float | None] = mapped_column(Float)
    speed: Mapped[float | None] = mapped_column(Float)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DelayEvent(Base):
    """One stop event of one trip on one service day, upserted as the feed refines it."""

    __tablename__ = "delay_events"
    __table_args__ = (
        Index("ix_delay_events_local", "local_date", "vehicle_type", "local_hour"),
        Index("ix_delay_events_stop", "stop_id", "local_date"),
        Index(
            "ix_delay_events_pending",
            "event_timestamp",
            postgresql_where=text("NOT occurred"),
            sqlite_where=text("NOT occurred"),
        ),
        {"postgresql_partition_by": "RANGE (service_date)"},
    )

    service_date: Mapped[date] = mapped_column(Date, primary_key=True)
    trip_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    stop_sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    route_id: Mapped[str | None] = mapped_column(String(100))
    stop_id: Mapped[str | None] = mapped_column(String(100))
    vehicle_type: Mapped[int | None] = mapped_column(SmallInteger)
    delay_seconds: Mapped[int] = mapped_column(Integer)
    event_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    update_count: Mapped[int] = mapped_column(Integer, default=1)
    occurred: Mapped[bool] = mapped_column(Boolean, default=False)
    local_date: Mapped[date] = mapped_column(Date)
    local_hour: Mapped[int] = mapped_column(SmallInteger)
    local_weekday: Mapped[int] = mapped_column(SmallInteger)


class DelayRollup(Base):
    """Hourly aggregate of occurred delay events; outlives the event partitions."""

    __tablename__ = "delay_rollup_hourly"

    local_date: Mapped[date] = mapped_column(Date, primary_key=True)
    local_hour: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    route_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    vehicle_type: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    local_weekday: Mapped[int] = mapped_column(SmallInteger)
    sample_count: Mapped[int] = mapped_column(Integer)
    delay_sum: Mapped[int] = mapped_column(BigInteger)
    delay_max: Mapped[int] = mapped_column(Integer)
    delay_min: Mapped[int] = mapped_column(Integer)
    on_time_count: Mapped[int] = mapped_column(Integer)
    delayed_count: Mapped[int] = mapped_column(Integer)
    median_seconds: Mapped[float | None] = mapped_column(Float)


class WeatherObservation(Base):
    __tablename__ = "weather_observations"
    __table_args__ = (UniqueConstraint("location_key", "observed_at", name="uq_weather_hour"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    location_key: Mapped[str] = mapped_column(String(80))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    temperature_c: Mapped[float | None] = mapped_column(Float)
    apparent_temperature_c: Mapped[float | None] = mapped_column(Float)
    precipitation_mm: Mapped[float | None] = mapped_column(Float)
    rain_mm: Mapped[float | None] = mapped_column(Float)
    snowfall_cm: Mapped[float | None] = mapped_column(Float)
    wind_speed_kmh: Mapped[float | None] = mapped_column(Float)
    wind_gusts_kmh: Mapped[float | None] = mapped_column(Float)
    humidity_pct: Mapped[float | None] = mapped_column(Float)
    cloud_cover_pct: Mapped[float | None] = mapped_column(Float)
    weather_code: Mapped[int | None] = mapped_column(Integer)


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(60))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20))
    records_count: Mapped[int] = mapped_column(Integer, default=0)
    error_summary: Mapped[str | None] = mapped_column(String(500))
