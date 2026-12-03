from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, Index, Integer, String, UniqueConstraint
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


class DelayObservation(Base):
    __tablename__ = "delay_observations"
    __table_args__ = (Index("ix_delay_observations_time", "observed_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    trip_id: Mapped[str | None] = mapped_column(String(120))
    route_id: Mapped[str | None] = mapped_column(String(100))
    stop_id: Mapped[str | None] = mapped_column(String(100))
    stop_sequence: Mapped[int | None] = mapped_column(Integer)
    delay_seconds: Mapped[int | None] = mapped_column(Integer)
    event_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(40), default="gtfs-realtime")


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
