# Database

Alembic owns schema migrations. PostgreSQL is used in Docker; SQLite is the local default for a zero-setup API and isolated tests. Set `DATABASE_URL` for either backend.

```mermaid
erDiagram
  ROUTES ||--o{ TRIPS : serves
  TRIPS ||--o{ STOP_TIMES : schedules
  STOPS ||--o{ STOP_TIMES : visits
  CALENDAR_SERVICES ||--o{ CALENDAR_EXCEPTIONS : adjusts
  ROUTES ||--o{ VEHICLE_POSITIONS : identifies
  ROUTES ||--o{ DELAY_EVENTS : identifies
  TRIPS ||--o{ DELAY_EVENTS : updates
  STOPS ||--o{ DELAY_EVENTS : locates
  ROUTES { string route_id PK }
  STOPS { string stop_id PK }
  TRIPS { string trip_id PK }
  STOP_TIMES { int id PK; string trip_id; string stop_id; int stop_sequence }
  CALENDAR_SERVICES { string service_id PK; date start_date; date end_date }
  CALENDAR_EXCEPTIONS { int id PK; string service_id; date service_date; int exception_type }
  VEHICLE_POSITIONS { int id PK; string vehicle_id; datetime observed_at; float latitude; float longitude }
  DELAY_EVENTS { date service_date PK; string trip_id PK; int stop_sequence PK; int delay_seconds; boolean occurred }
  DELAY_ROLLUP_HOURLY { date local_date PK; int local_hour PK; string route_id PK; int vehicle_type PK; int sample_count }
  WEATHER_OBSERVATIONS { int id PK; datetime observed_at; float temperature_c }
  INGESTION_RUNS { int id PK; string source; string status }
```

Tables: `routes`, `stops`, `trips`, `stop_times`, `calendar_services`, `calendar_exceptions`, `vehicle_positions`, `delay_events`, `delay_rollup_hourly`, `weather_observations`, `ingestion_runs`. `delay_events` has one row per stop event, keyed by `(service_date, trip_id, stop_sequence)`, and retains event and matched schedule timestamps when known. Vehicle snapshots are unique per vehicle and source timestamp; weather is unique per location/hour. Delay is nullable and values are seconds. All times are UTC. GTFS identifiers are preserved as strings because they are provider-owned identifiers, not integers.

The API creates tables during startup for simple local use. Production initialization should use `alembic upgrade head`. The second migration adds nullable event/schedule timestamps to an existing legacy delay table (it does nothing on fresh schemas) and the third creates the event and rollup tables. Future changes should use explicit Alembic operations and preserve collected history when refreshing static GTFS.

## Delay events and rollup
- `delay_events` is upserted: a repeated snapshot updates `delay_seconds`, timestamps and `last_observed_at`, increments `update_count` and keeps `first_observed_at`. An older snapshot never overwrites a newer one. `occurred` latches to true once the event time has passed (or after `OCCURRED_GRACE_SECONDS` via housekeeping). `local_date`, `local_hour` and `local_weekday` are computed in Europe/Budapest from `coalesce(event_timestamp, last_observed_at)` at each write. `vehicle_type` is copied from `routes.route_type` at write time.
- On PostgreSQL the table is `PARTITION BY RANGE (service_date)` with daily partitions `delay_events_pYYYYMMDD` (from `today-2` to `today+PARTITION_AHEAD_DAYS`), created by the collector and migration `0003`. There is no default partition. Partitions older than `EVENT_RETENTION_DAYS` (30) are dropped; on SQLite the same retention is a `DELETE`. Indexes: `(local_date, vehicle_type, local_hour)`, `(stop_id, local_date)`, and a partial index on `event_timestamp` where `NOT occurred`.
- `delay_rollup_hourly` holds hourly counts, sum, min, max, on-time and delayed counts and a per-cell median for occurred events, refreshed per local date for today and the two days before it (the days `mark_occurred` can still change). Rows are kept for `ROLLUP_RETENTION_DAYS` (365). The median is not additive, so median queries use `delay_events`. Where an average query also returns `median_delay_seconds` from the rollup, that value is the sample-weighted mean of the cell medians (approximate).
- Only a sample of trips is stored (see `documentation.md` section 9.1). Retention for weather stays `RETENTION_DAYS`; vehicle positions are kept `VEHICLE_POSITION_RETENTION_HOURS`.
- Migration `0003` renames `delay_observations` to `delay_observations_legacy` and never drops it. `scripts.migrate_legacy_delays` converts it into events.
