# Budapest Transit Analytics — Implementation Plan

## Goal and constraints

Deliver a maintainable full-stack MVP that collects official BKK GTFS-Realtime snapshots, optionally imports static GTFS, persists normalized data, exposes analytics and weather APIs, and renders a usable dashboard. The application must expose empty/unavailable states when credentials or observations are absent. No current feed can supply historical observations; history begins when this collector is run.

## Environment inspection

- Initial workspace was empty and not a Git repository.
- Available: Python 3.14.4, Node 25.9.2, npm 11.21.2, Docker 29.8.0, `uv`, pytest and GitHub CLI.
- GitHub CLI has an active `HunorKiss` profile but its token is invalid; repository creation and remote verification cannot currently be performed.
- No project-specific or exec-plan skill is installed. Relevant installed general skills were inspected; none improves this application build.
- Use Python `>=3.12` compatibility and stable package ranges; validate dependency compatibility as implementation proceeds.

## Proposed architecture and stack

- **Backend:** Python 3.12+, FastAPI, Pydantic Settings, SQLAlchemy 2, Alembic, PostgreSQL/psycopg, httpx, `gtfs-realtime-bindings`, pandas and scikit-learn. A database URL override supports isolated tests. API handlers delegate to provider, ingestion, analytics and prediction services.
- **Frontend:** React + TypeScript + Vite, Tailwind CSS, TanStack Query, Leaflet/react-leaflet, Recharts and Lucide icons. Use a small custom component system rather than pulling in a generator-heavy UI framework; keep keyboard and loading/error/empty states explicit.
- **Infrastructure:** Docker Compose for API, frontend, and PostgreSQL; CI for Python and frontend checks. A configurable asyncio collector is sufficient initially; no Redis or separate queue until load requires it.
- **API:** Versioned REST under `/api/v1`; generated FastAPI OpenAPI. Frontend consumes normalized backend contracts and polls at a configurable interval. Secrets never enter client configuration.

## Module breakdown

```text
backend/app/{api,core,database,models,schemas,services,ingestion,ml}
backend/alembic/                 # schema migrations
backend/tests/                   # isolated unit and API tests
frontend/src/{components,features,services,types,pages}
scripts/                         # GTFS import, collector, training entrypoints
docs/                            # architecture, schema, APIs, data, ML, tests
```

Keep the application small enough to operate locally. Avoid empty planned modules; add a module when its behavior is implemented.

## Database schema (planned)

- `routes(route_id PK, agency_id, short_name, long_name, route_type, source_version)`
- `stops(stop_id PK, name, latitude, longitude, location_type, source_version)`
- `trips(trip_id PK, route_id FK, service_id, headsign, direction_id, source_version)`
- `calendar_services(service_id PK, weekday flags, start_date, end_date)` plus `calendar_exceptions(service_id FK, service_date, exception_type)`
- `stop_times(trip_id FK, stop_id FK, stop_sequence, arrival_seconds, departure_seconds, PK(trip_id, stop_sequence))`
- `vehicle_positions(id PK, vehicle_id, trip_id nullable, route_id nullable, lat/lon, bearing, speed, observed_at UTC, ingested_at UTC, source)`; uniqueness prevents duplicate vehicle/feed observations.
- `delay_observations(id PK, trip_id, route_id, stop_id nullable, stop_sequence nullable, delay seconds nullable, event timestamp nullable, matched schedule timestamp nullable, observed_at UTC, source)`
- `weather_observations(id PK, location_key, observed_at UTC, variables nullable, source)` with unique `(location_key, observed_at)`.
- `ingestion_runs(id PK, source, started_at, finished_at, status, counts, safe_error_summary)`.
- Model artifact/evaluation files live under ignored `ml/artifacts/`; no prediction table is needed for the current on-demand endpoint.

Index route/trip/stop foreign keys and observation timestamps. Keep coordinates as numeric latitude/longitude initially; add PostGIS only if demonstrated spatial queries warrant the operational cost. Version GTFS imports using dataset hash and update tables transactionally. Store UTC; derive Budapest local date/hour at query time. Delay observations remain nullable when the source lacks a reliable delay.

## External data strategy

- **BKK static GTFS:** provide a configurable official dataset URL and a repeatable ZIP/CSV importer. Validate required columns/identifiers; upsert records and record the feed hash. Do not commit downloaded feeds.
- **BKK GTFS-Realtime:** backend-only httpx client for VehiclePositions, TripUpdates and Alerts, with BKK key query parameter, no key logging, timeout, response-size and protobuf validation, and bounded error handling. Poll at 15 seconds by default (minimum 5). Identify FUTÁR API use only if an official OpenAPI source demonstrates a missing capability; avoid duplicate collection.
- **Open-Meteo:** modular client for Budapest coordinates, `Europe/Budapest`, forecast/current and archive hourly fields. Cache for configurable TTL, normalize timestamps to UTC, upsert observations, and join transit observations by nearest matching hour. No key is needed for standard non-commercial API access; document applicable terms and attribution.
- A missing BKK key produces a clear degraded status and no fabricated vehicle content. Fixtures keep provider parsers testable offline.

## Collection and delay processing

1. Scheduler creates a run record, fetches VehiclePositions and TripUpdates independently, validates protobufs, and records source freshness/counts. Alerts are not persisted in this version.
2. Normalize entities, IDs, timestamps and route/trip linkage; persist idempotently in one bounded transaction per feed.
3. Parse TripUpdate stop events and preserve explicit arrival/departure delay seconds. Where delay is absent but an actual/estimated event timestamp and scheduled GTFS stop time are both available, compute their difference. Never use geographic proximity as delay evidence.
4. Classify with configurable on-time range `[-60,+60]`, delayed `>60`, early `<-60` seconds. Missing values stay null.
5. Apply configurable retention in UTC and protect GTFS references used by observations.

## Analytics and machine learning

- Analytics SQL/pandas aggregations return average, median, max, on-time/delayed rates, counts and distributions with explicit null handling. Filters cover route/type/stop/range/local hour/weekday. Mark sparse groups with sample counts; allow inspection of underlying observations.
- ML baseline: training-period global mean. Candidate: ExtraTreesRegressor with DictVectorizer on time, route, stop, vehicle type and matched hourly weather. Split chronologically; report MAE/RMSE/R² plus validation MAE by route/type/hour. Do not serve a candidate until it beats baseline on held-out data. No artifact or adequate sample means API reports unavailable and dashboard explains why.
- Prediction payload explicitly includes `prediction`, model version, issue time, context, and uncertainty only if empirically calibrated. It never shares the observed-delay field.

## Frontend structure

- App shell with responsive navigation to Overview, Live Map, Analytics, Heatmaps, Predictions and System Status.
- Overview: real API health/count/freshness, delay summary, weather, trend, and map preview; unavailable modules render explanatory states.
- Live map: Leaflet vehicle/stop layers, type/line filters, search, popups, refresh/freshness badge. Vehicle icons derive from route type; no unsupported metro position is invented.
- Analytics: query filters, KPI cards, time-series and distribution charts.
- Heatmaps: line/hour charts and stop map layer with common diverging delay scale, sample counts and observation drilldown.
- Predictions: input context and model status, clearly separated from observations.
- TanStack Query handles cache, polling, retry policy and errors; typed client centralizes API contracts.

## Security and reliability

- Pydantic validates environment values and query limits. Keep CORS allowlist explicit; limit date ranges/page sizes; parameterize all database access.
- BKK key remains backend-only, is attached only to BKK host requests, and is redacted from URLs, logs and safe errors. `.env` and local data are ignored.
- Use provider timeouts, bounded retries/backoff, response size limits, freshness reporting and per-feed status. Do not leak tracebacks or credentials in API errors.
- Configure retention; use UTC timestamps and normalized data. No personally identifying vehicle operators are collected.

## Testing strategy

- Backend unit tests: GTFS import/calendar, protobuf normalization, matching, delay thresholds, timezone conversion, weather normalization, aggregations, feature generation, chronological split and metrics.
- Integration/API tests: SQLite test database, migrations where practical, mocked HTTP, ingestion persistence and endpoint schemas. Never require live keys.
- Frontend Vitest/RTL: dashboard states, filters, map marker data, analytics and predictions. Typecheck/lint/build in CI. Add a lightweight Playwright smoke workflow if browser dependencies are practical in CI.
- Run checks before reporting outcomes; record limitations accurately.

## Milestones and checklist

- **1 Foundation — implemented.** FastAPI/React scaffold, PostgreSQL Compose config, SQLite local/test path, Alembic migrations, environment files, CI and health endpoint are in place. API health tests and the frontend production build pass. Compose service startup remains unverified because the local Docker socket is inaccessible.
- **2 Data integration — implemented with provider limits.** Static GTFS routes/stops/trips/stop times/calendars import; GTFS-Realtime vehicle/trip updates parse and persist; delay matching and Open-Meteo current/archive clients/import are implemented. BKK Alerts persistence and live provider verification remain outstanding.
- **3 Live dashboard — implemented.** Map, stop layer, route/type filters, matched vehicle delay popup, polling, freshness and empty states are present. No real positions were available without a BKK key.
- **4 Analytics — implemented.** Date/route/type/weekday/aggregation filters, line/stop/hour aggregates, stop map, sample counts and underlying observation inspection are present. Real historical coverage starts only after collection.
- **5 ML — workflow implemented, model unavailable by design.** Chronological ExtraTrees training, weather features, baseline evaluation and guarded prediction API/UI are present. No trained model is bundled and no performance result is claimed.
- **6 Finalization — local checks pass; external setup pending.** Backend tests, Ruff, frontend typecheck/lint/format/Vitest/build and npm audit pass; Compose configuration validates. Docker runtime is blocked by local socket permissions. Private GitHub creation is pending valid `gh` authentication.

## Risks and mitigations

- **BKK access/key/feed changes:** provider configuration, clear feed status, fixtures, and documented manual key setup.
- **No historical backfill from realtime:** collector explicitly starts the observation history; show sample counts and model readiness.
- **GTFS-realtime identifiers don’t match static IDs:** preserve raw identifiers, attempt documented matching paths, leave unmatched values null.
- **Schedule service calendar complexity:** evaluate calendar + exception dates against Budapest service date and test holidays/timezones.
- **Sparse delay observations:** minimum sample count, explicit unknowns, baseline fallback only with enough training samples, no unsupported performance claims.
- **Docker/package/platform variability:** pinned compatible ranges, lockfiles, reproducible commands and CI.
- **GitHub credential unavailable:** finish locally, provide the precise `gh auth login` and repository-create steps, never overwrite/push without review.

## External references checked

- BKK OpenData data sources: https://opendata.bkk.hu/data-sources
- Open-Meteo Forecast docs: https://open-meteo.com/en/docs
- Open-Meteo Historical Weather docs: https://open-meteo.com/en/docs/historical-weather-api

