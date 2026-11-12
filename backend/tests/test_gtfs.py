import io
import zipfile

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.database import Base
from app.models import CalendarException, CalendarService, Route, Stop, StopTime, Trip
from app.services import gtfs
from app.services.gtfs import import_gtfs_zip, scheduled_stop_timestamp


def make_feed() -> bytes:
    files = {
        "routes.txt": "route_id,route_short_name,route_long_name,route_type\nr1,1,Test line,3\n",
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\ns1,Test stop,47.5,19.0\n",
        "trips.txt": "route_id,service_id,trip_id,trip_headsign\nr1,s1,t1,Terminus\n",
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\nt1,25:01:00,25:01:20,s1,1\n"
        ),
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
            "s1,1,1,1,1,1,0,0,20260101,20261231\n"
        ),
        "calendar_dates.txt": "service_id,date,exception_type\ns1,20261225,2\n",
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_gtfs_import_supports_after_midnight_times_and_is_repeatable():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        first = import_gtfs_zip(make_feed(), db)
        second = import_gtfs_zip(make_feed(), db)
        assert first["stop_times"] == 1
        assert first["sha256"] == second["sha256"]
        assert db.scalar(select(Route.route_id)) == "r1"
        assert db.scalar(select(StopTime.arrival_seconds)) == 90_060
        assert len(db.scalars(select(CalendarException)).all()) == 1
        scheduled = scheduled_stop_timestamp(db, "t1", "s1", 1, "20261228")
        assert scheduled.isoformat() == "2026-12-29T00:01:20+00:00"
        assert scheduled_stop_timestamp(db, "t1", "s1", 1, "20261225") is None


def make_large_feed(trips: int, stops_per_trip: int) -> bytes:
    """Build a feed whose stop_times span several insert batches."""
    routes = ["route_id,route_short_name,route_long_name,route_type", "r1,1,Test line,3"]
    stops = ["stop_id,stop_name,stop_lat,stop_lon"]
    trip_lines = ["route_id,service_id,trip_id,trip_headsign"]
    stop_times = ["trip_id,arrival_time,departure_time,stop_id,stop_sequence"]
    for s in range(stops_per_trip):
        stops.append(f"s{s},Stop {s},47.5,19.0")
    for t in range(trips):
        trip_lines.append(f"r1,svc1,t{t},Terminus")
        for s in range(stops_per_trip):
            clock = f"{6 + s:02d}:00:00"
            stop_times.append(f"t{t},{clock},{clock},s{s},{s}")
    files = {
        "routes.txt": "\n".join(routes) + "\n",
        "stops.txt": "\n".join(stops) + "\n",
        "trips.txt": "\n".join(trip_lines) + "\n",
        "stop_times.txt": "\n".join(stop_times) + "\n",
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
            "svc1,1,1,1,1,1,1,1,20260101,20261231\n"
        ),
        "calendar_dates.txt": "service_id,date,exception_type\nsvc1,20260101,1\n",
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_gtfs_import_batches_rows_and_persists_counts(monkeypatch):
    # Force a tiny batch so the import must span multiple bulk-insert batches.
    monkeypatch.setattr(gtfs, "_BATCH_SIZE", 7)
    trips, stops_per_trip = 20, 5
    expected_stop_times = trips * stops_per_trip
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        summary = import_gtfs_zip(make_large_feed(trips, stops_per_trip), db)
        assert summary["routes"] == 1
        assert summary["stops"] == stops_per_trip
        assert summary["trips"] == trips
        assert summary["stop_times"] == expected_stop_times
        assert summary["calendar_services"] == 1
        assert summary["calendar_exceptions"] == 1
        assert set(summary) == {
            "routes",
            "stops",
            "trips",
            "stop_times",
            "calendar_services",
            "calendar_exceptions",
            "sha256",
        }
        # Rows actually landed in the database, not just counted.
        assert db.scalar(select(func.count()).select_from(Route)) == 1
        assert db.scalar(select(func.count()).select_from(Stop)) == stops_per_trip
        assert db.scalar(select(func.count()).select_from(Trip)) == trips
        assert db.scalar(select(func.count()).select_from(StopTime)) == expected_stop_times
        assert db.scalar(select(func.count()).select_from(CalendarService)) == 1
        assert db.scalar(select(func.count()).select_from(CalendarException)) == 1
