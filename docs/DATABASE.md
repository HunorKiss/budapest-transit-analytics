# Database

Alembic owns schema migrations. PostgreSQL is used in Docker; SQLite is the local default for a zero-setup API and isolated tests. Set `DATABASE_URL` for either backend.

```mermaid
erDiagram
  ROUTES ||--o{ TRIPS : serves
  TRIPS ||--o{ STOP_TIMES : schedules
  STOPS ||--o{ STOP_TIMES : visits
  CALENDAR_SERVICES ||--o{ CALENDAR_EXCEPTIONS : adjusts
  ROUTES ||--o{ VEHICLE_POSITIONS : identifies
  ROUTES ||--o{ DELAY_OBSERVATIONS : identifies
  TRIPS ||--o{ DELAY_OBSERVATIONS : updates
  STOPS ||--o{ DELAY_OBSERVATIONS : locates
  ROUTES { string route_id PK }
  STOPS { string stop_id PK }
  TRIPS { string trip_id PK }
  STOP_TIMES { int id PK; string trip_id; string stop_id; int stop_sequence }
  CALENDAR_SERVICES { string service_id PK; date start_date; date end_date }
  CALENDAR_EXCEPTIONS { int id PK; string service_id; date service_date; int exception_type }
  VEHICLE_POSITIONS { int id PK; string vehicle_id; datetime observed_at; float latitude; float longitude }
  DELAY_OBSERVATIONS { int id PK; int delay_seconds; datetime observed_at }
  WEATHER_OBSERVATIONS { int id PK; datetime observed_at; float temperature_c }
  INGESTION_RUNS { int id PK; string source; string status }
```

Tables: `routes`, `stops`, `trips`, `stop_times`, `calendar_services`, `calendar_exceptions`, `vehicle_positions`, `delay_observations`, `weather_observations`, `ingestion_runs`. Delay observations retain source event and matched schedule timestamps when known. Vehicle snapshots are unique per vehicle and source timestamp; weather is unique per location/hour. Delay is nullable and values are seconds. All times are UTC. GTFS identifiers are preserved as strings because they are provider-owned identifiers, not integers.

The API creates tables during startup for simple local use. Production initialization should use `alembic upgrade head`. The second migration adds nullable event/schedule timestamps to existing delay tables and is safe for fresh schemas too. Future changes should use explicit Alembic operations and preserve collected history when refreshing static GTFS.
