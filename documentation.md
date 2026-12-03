# Budapest Transit Analytics — Technical Documentation

This document is the complete technical reference for the Budapest Transit Analytics application: what it does, how to use it, the data it relies on, its sources, the technology stack, the system architecture, the database schema, the API surface, and the machine-learning training pipeline.

**Attribution:** Data source: BKK Zrt., CC BY 4.0. Weather data by [Open-Meteo](https://open-meteo.com/).

---

## 1. Overview

Budapest Transit Analytics is a data-driven web application built around official Budapest public-transport data. It does three things:

1. **Collects and stores** real-time vehicle positions and trip-update delays from the BKK GTFS-Realtime feed, alongside the static GTFS schedule and hourly weather.
2. **Analyzes** the collected observations: live map, delay aggregates by line/stop/hour/date, and heatmaps.
3. **Predicts** expected delay for a given route/stop/time using a chronologically trained model that is published only when it demonstrably beats a simple baseline.

A core design principle, enforced in code, is **honesty about data**: delays are never inferred from vehicle position alone, missing delay is treated as unknown (not zero), and a prediction model is never exposed unless it outperforms the training-mean baseline on a held-out, time-ordered validation window.

---

## 2. Features

### 2.1 Dashboard sections

The React dashboard has six navigable sections (defined in `frontend/src/App.tsx`):

| Section | Purpose |
| --- | --- |
| **Overview** | Network summary: vehicles on the move, average delay, delayed services, delay observation count; live map preview; lines to watch; collection status; current weather. |
| **Live Map** | Full Leaflet map of current vehicle positions (last 10 minutes), with a line filter and route/delay popups. Shows a clear empty state when no vehicles are available. |
| **Analytics** | Delay aggregates by route and by date, with filters (date range, route, vehicle type, weekday) and average/median aggregation. Exposes sample counts. |
| **Heatmaps** | Spatial/temporal delay views built from the same aggregate endpoints. |
| **Predictions** | Model status and delay predictions. Stays unavailable with an explanation until a validated model exists. |
| **Data Sources** | Data provenance, BKK configuration state, recent ingestion runs, and attribution. |

### 2.2 Backend capabilities

- BKK GTFS-Realtime clients for `VehiclePositions.pb` and `TripUpdates.pb` (protobuf), with timeouts and credential-safe error handling.
- Repeatable, memory-bounded static GTFS importer (streams and batches the ~6M-row feed).
- Nullable delay calculation and a configurable classification rule (early / on-time / delayed).
- Open-Meteo current-weather and historical hourly-archive integration.
- Date/route/type/weekday-filtered delay aggregation with sample counts.
- Chronological ML training with a baseline-beating publish gate and a guarded prediction endpoint.

---

## 3. User guide

All commands assume the Docker Compose stack is running (`docker compose up -d --build`) and are run from the project root.

### 3.1 Start the stack

```bash
docker compose up -d --build
```

- Dashboard: [http://localhost:5173](http://localhost:5173)
- API docs: [http://localhost:8000/docs](http://localhost:8000/docs)

### 3.2 Using the dashboard

1. **Overview** gives the current state at a glance. If the backend is unreachable, a banner explains it; if no BKK key is set, a banner points to the Data Sources setup guide.
2. **Live Map** shows vehicles collected in the last 10 minutes. It is empty until the collector has run; this is expected and labeled.
3. **Analytics / Heatmaps** become meaningful once delay observations accumulate. Use the filters to narrow by date range, route, vehicle type, and weekday, and switch between average and median.
4. **Predictions** shows "unavailable" until a model is trained and validated, then displays predicted delay and the model's evaluation metrics.
5. **Data Sources** shows whether the BKK key is configured and lists recent ingestion runs with their status and record counts.

### 3.3 Loading data (operator workflow)

**Step 1 — The realtime collector runs automatically.** The dedicated `collector` service starts with the stack and polls both feeds every `BKK_POLL_INTERVAL_SECONDS` (default 15, minimum 5), persisting results. It has `restart: unless-stopped`, so it resumes after crashes and host/Docker restarts without manual intervention. Monitor it:

```bash
curl -s http://localhost:8000/api/v1/system/data-status
```

Pause, resume, or follow collection independently of the rest of the stack:

```bash
docker compose stop collector     # pause
docker compose start collector    # resume
docker compose logs -f collector  # follow
```

**Step 2 — Import the static GTFS schedule:**

```bash
docker compose exec api python -m scripts.import_gtfs "https://go.bkk.hu/api/static/v1/public-gtfs/budapest_gtfs.zip"
```

Prints a summary (`routes`, `stops`, `trips`, `stop_times`, `calendar_services`, `calendar_exceptions`) and a SHA-256 feed fingerprint.

**Step 3 — Import historical hourly weather** (≤ 32 days per call):

```bash
docker compose exec api python -m scripts.import_weather 2026-11-01 2026-11-13
```

For weather to contribute to the model, import the window that overlaps the collector's delay history.

**Step 4 — Train the model** (needs ≥ 500 non-null delay observations):

```bash
docker compose exec api python -m scripts.train_model
```

Prints the result dict. On success the Predictions page becomes available; verify with `GET /api/v1/predictions/model-status`.

### 3.4 Data persistence

| Action | Database | Model artifacts |
| --- | --- | --- |
| `stop` / `start` | preserved | preserved |
| `down` | preserved | preserved |
| `up --build` | preserved | preserved |
| `down -v` | **deleted** | **deleted** |

The database lives in the `transit-db` volume and the model in the `model-artifacts` volume. Only `docker compose down -v` deletes them.

---

## 4. Data and data model

### 4.1 Data captured

- **Vehicle positions** — id, trip/route id, latitude/longitude, bearing, speed, observation time.
- **Delay observations** — trip/route/stop id, stop sequence, delay in seconds (nullable), realtime event timestamp, matched scheduled timestamp, observation time, source.
- **Static schedule** — routes, stops, trips, stop times (with after-midnight GTFS seconds), service calendars and calendar exceptions.
- **Weather** — hourly temperature, apparent temperature, precipitation, rain, snowfall, wind speed/gusts, humidity, cloud cover, weather code, keyed by location and hour.
- **Ingestion runs** — per-cycle audit log: source, start/finish, status, record count, redacted error summary.

### 4.2 Database schema

PostgreSQL (SQLite supported for local development). Timestamps are stored in UTC; `Europe/Budapest` is used for local display and calendar filters. Tables (from `backend/app/models.py`):

| Table | Key columns | Notes |
| --- | --- | --- |
| `routes` | `route_id` (PK), `short_name`, `long_name`, `route_type` | `route_type` is the GTFS vehicle type. |
| `stops` | `stop_id` (PK), `name`, `latitude`, `longitude` | |
| `trips` | `trip_id` (PK), `route_id`, `service_id`, `headsign` | |
| `stop_times` | `id` (PK), `trip_id`, `stop_id`, `stop_sequence`, `arrival_seconds`, `departure_seconds` | Unique `(trip_id, stop_sequence)`; seconds allow values ≥ 86400 for after-midnight times. |
| `calendar_services` | `service_id` (PK), weekday booleans, `start_date`, `end_date` | |
| `calendar_exceptions` | `id` (PK), `service_id`, `service_date`, `exception_type` | Unique `(service_id, service_date)`. |
| `vehicle_positions` | `id` (PK), `vehicle_id`, `trip_id`, `route_id`, lat/lon, `bearing`, `speed`, `observed_at`, `ingested_at` | Unique `(vehicle_id, observed_at)`; indexed on `observed_at`. |
| `delay_events` | PK `(service_date, trip_id, stop_sequence)`, `route_id`, `stop_id`, `vehicle_type`, `delay_seconds`, `event_timestamp`, `scheduled_timestamp`, `first_observed_at`, `last_observed_at`, `update_count`, `occurred`, `local_date`, `local_hour`, `local_weekday` | One upserted row per stop event. Range-partitioned by `service_date` on PostgreSQL (daily partitions `delay_events_pYYYYMMDD`). Primary training and analytics source. |
| `delay_rollup_hourly` | PK `(local_date, local_hour, route_id, vehicle_type)`, `local_weekday`, `sample_count`, `delay_sum`, `delay_max`, `delay_min`, `on_time_count`, `delayed_count`, `median_seconds` | Hourly aggregate of occurred events; kept for `ROLLUP_RETENTION_DAYS`. |
| `delay_observations_legacy` | former `delay_observations` columns | Renamed by migration `0003`; no ORM model, never dropped automatically. Convert with `python -m scripts.migrate_legacy_delays`. |
| `weather_observations` | `id` (PK), `location_key`, `observed_at`, 10 weather fields | Unique `(location_key, observed_at)`. |
| `ingestion_runs` | `id` (PK), `source`, `started_at`, `finished_at`, `status`, `records_count`, `error_summary` | Audit log. |

Schema changes are managed with Alembic migrations in `backend/alembic/versions/`.

### 4.3 Delay semantics

Delay is computed in `backend/app/services/delay.py`:

- If the realtime feed reports an explicit delay, that value is used.
- Otherwise, if **both** the actual event timestamp and the matched scheduled timestamp are known, delay = actual − scheduled.
- If neither is available, delay is `None` (unknown). Position alone is never treated as delay.

Classification uses `DELAY_THRESHOLD_SECONDS` (default 60): below −threshold is **early**, above +threshold is **delayed**, within the band is **on-time**, and `None` is **unknown**.

---

## 5. Data sources and attribution

- **BKK OpenData** — static GTFS ZIP and GTFS-Realtime protobuf feeds. Realtime endpoints: `VehiclePositions.pb` and `TripUpdates.pb` under `https://go.bkk.hu/api/query/v1/ws/gtfs-rt/full/`. The API key is held server-side and never exposed to the client or returned in errors. Attribution: **Data source: BKK Zrt., CC BY 4.0**. Portal: [https://opendata.bkk.hu/](https://opendata.bkk.hu/).
- **Open-Meteo** — current weather (`/v1/forecast`) and historical hourly archive (`/v1/archive`) for Budapest. Review the [terms](https://open-meteo.com/en/terms). Weather data by Open-Meteo.
- **OpenStreetMap** — base map tiles in the Leaflet view, with standard OSM attribution.

---

## 6. Technology stack

**Backend:** Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy 2, Alembic, PostgreSQL (SQLite for local dev), httpx, GTFS-Realtime protobuf bindings, pandas/scikit-learn, joblib.

**Frontend:** React 18, TypeScript, Vite, Tailwind CSS, TanStack Query (data fetching/caching), Leaflet + react-leaflet (map), Recharts (charts), lucide-react (icons).

**Tooling / infra:** Docker Compose (db + api + web), GitHub Actions CI, Ruff + pytest (backend), ESLint + Prettier + Vitest + tsc (frontend).

---

## 7. Architecture

### 7.1 Services

Docker Compose runs four services (`docker-compose.yml`):

- **db** — `postgres:16-alpine`, data in the `transit-db` named volume, health-checked.
- **api** — FastAPI app built from `backend/`; model artifacts in the `model-artifacts` named volume; depends on a healthy db.
- **collector** — the realtime ingestion worker, built from the same `backend/` image but running `python -m app.ingestion` instead of the web server. It has `restart: unless-stopped` and depends on a healthy db. It writes to the database only and is intentionally not part of the request/response path.
- **web** — Vite dev server built from `frontend/`, pointed at the api via `VITE_API_URL`.

Running the collector as its own service means it starts automatically with the stack, restarts on failure, and is unaffected by api container rebuilds.

### 7.2 Backend layout

```
backend/app/
  main.py                 FastAPI app wiring and router registration
  api.py                  Versioned HTTP endpoints (/api/v1/*), thin handlers
  database.py             SQLAlchemy engine/session, declarative Base
  models.py               ORM models (the schema in section 4.2)
  ingestion.py            Realtime collector loop + housekeeping/retention
  ml.py                   Training, evaluation, model status, prediction
  core/config.py          Pydantic settings loaded from .env
  services/
    bkk.py                GTFS-Realtime fetch + normalization
    gtfs.py               Static GTFS import (streaming/batched) + schedule lookup
    weather.py            Open-Meteo current/history clients + normalization
    delay.py              Delay calculation and classification
    analytics.py          Overview + delay aggregation queries
backend/scripts/
  import_gtfs.py          CLI: import static GTFS from a URL
  import_weather.py       CLI: import historical hourly weather for a date range
  train_model.py          CLI: stream observations and train the model
```

Handlers in `api.py` are deliberately thin: provider access, GTFS parsing, delay math, analytics, and ML live in focused service/module files, per the project conventions.

### 7.3 Request flow

The React client polls the versioned FastAPI API through TanStack Query. The API reads persisted observations from PostgreSQL and, for weather/prediction, calls providers or loads the trained model artifact. The collector writes new observations into the same database on its own schedule.

---

## 8. API reference

Base path: `/api/v1`. Full generated docs at `/docs` and `/openapi.json`.

| Method & path | Description |
| --- | --- |
| `GET /health` | Liveness check. |
| `GET /vehicles?line=` | Latest position per vehicle in the last 10 minutes, with vehicle type and recent reported delay; optional route filter. |
| `GET /routes` | Routes with metadata. |
| `GET /stops` | Stops with coordinates. |
| `GET /analytics/overview` | Network summary metrics. |
| `GET /analytics/delays` | Raw delay observations (filterable; `limit` 1–1000). |
| `GET /analytics/delays/by-line` | Delay aggregate by route (filters + average/median). |
| `GET /analytics/delays/by-stop` | Delay aggregate by stop. |
| `GET /analytics/delays/by-hour` | Delay aggregate by local hour. |
| `GET /analytics/delays/by-date` | Delay aggregate by local date. |
| `GET /weather/current` | Current Budapest weather (503 if provider down). |
| `GET /weather/history?start_date=&end_date=` | Historical hourly weather (≤ 32 days). |
| `GET /predictions/model-status` | Evaluation report if a validated model exists, plus collected-observation count; otherwise an unavailable reason. |
| `GET /predictions/delay?route_id=&stop_id=&stop_sequence=&at=` | Predicted delay (503 until a model is available). |
| `GET /system/data-status` | BKK config flag, realtime freshness, weather provider, recent ingestion runs. |

Filters on the analytics endpoints: `route_id`, `vehicle_type`, `stop_id`, `start_date`, `end_date`, `hour` (0–23), `weekday` (0–6), `aggregation` (`average`/`median`). An end date before the start date returns HTTP 422.

---

## 9. Ingestion (the realtime collector)

`backend/app/ingestion.py` runs an async loop (`run_collector`), launched by the dedicated `collector` Compose service (`python -m app.ingestion`). Each cycle:

1. Fetches `VehiclePositions.pb`, normalizes it, and inserts new positions (deduplicated by `(vehicle_id, observed_at)`).
2. Fetches `TripUpdates.pb` and normalizes it. Rows without `trip_id`, `stop_sequence` or service date are skipped and counted; no date is invented. Trips are then sampled (see below). For kept rows the delay is the explicit RT delay, else actual − scheduled (the schedule is looked up only for sampled rows without a reported delay). Rows with unknown delay are skipped (unknown is not zero). Delays outside `[DELAY_MIN_SECONDS, DELAY_MAX_SECONDS]` (default −1800 / 7200) are dropped and counted, never clamped, and never overwrite a stored good value. Kept events are upserted in chunks of `UPSERT_CHUNK_SIZE` (`ON CONFLICT DO UPDATE`, newest snapshot wins, `update_count` incremented, `occurred` latches to true).
3. Records an `ingestion_runs` row per source with status and record count; provider URLs and exception text are never persisted (only the exception type), to avoid leaking credentials.
4. Every `HOUSEKEEPING_INTERVAL_SECONDS` (600): creates daily partitions (`today-2` to `today+PARTITION_AHEAD_DAYS`), marks events as occurred once `event_timestamp <= now - OCCURRED_GRACE_SECONDS`, refreshes the rollup for today and yesterday, and deletes vehicle positions older than `VEHICLE_POSITION_RETENTION_HOURS` (2) in batches.
5. Once per day: drops `delay_events` partitions older than `EVENT_RETENTION_DAYS` (30), prunes rollup rows older than `ROLLUP_RETENTION_DAYS` (365) and deletes weather older than `RETENTION_DAYS` (90, weather only).
The loop sleeps for `BKK_POLL_INTERVAL_SECONDS` between cycles. If the tables do not exist yet (API not migrated), the collector logs a warning and retries after 10 s.

### 9.1 Sampling and storage
- **Trip sampling:** a trip is kept when `blake2b(trip_id)/2^64 < rate(vehicle_type)`, so a sampled trip is kept in every snapshot. Defaults (`SAMPLING_RATES`): metro, tram, rail, ferry 1.0; trolleybus 0.5; bus 0.15; unknown types `SAMPLING_DEFAULT_RATE` 0.1.
- **Time-of-day balance:** at most `SAMPLING_CELL_DAILY_CAP` (8000) new events per (local date, vehicle type, local hour); each new stop event counts, not each trip. Peak hours hit the cap first. Events that are already stored keep updating when a cell is full.
- **Map effect:** `/vehicles` reads delays from `delay_events` (last 5 minutes), so vehicles outside the sample show `delay_seconds: null`.
- **Rollup:** averages and on-time/delayed percentages are answered from `delay_rollup_hourly` unless the request has a `stop_id` filter or groups by stop. Medians are not additive, so median requests, `stop_id` filters and the stop dimension read `delay_events` and only cover `EVENT_RETENTION_DAYS`. `overview` takes count, average and delayed percent from the rollup and the median from `delay_events`, both limited to the event retention window. With `aggregation=average`, the `median_delay_seconds` field of by-line/by-date rows is approximate: it is the sample-weighted mean of the per-hour-cell medians stored in the rollup (the average when no cell has a median). `aggregation=median` returns the exact median.
- **Occurred:** analytics and training count only occurred events. The stored delay is BKK's last reported value for the event, not an independent measurement.
- **Legacy data:** `python -m scripts.migrate_legacy_delays` (`--table`, `--since/--until`, `--window-minutes`, `--dry-run`) converts legacy rows. Their service date is approximated as the local date of `event_timestamp − 3 h`.

### 9.2 Data readiness
`python -m scripts.data_readiness` (in Docker: `docker compose exec api python -m scripts.data_readiness`) counts occurred events. A covered day has at least `READY_MIN_EVENTS_PER_DAY` (5000) events. Defaults: 14 covered days (each weekday seen twice), 8 weekdays, 4 weekend days, 200,000 events (about 130 rows per training cell at the 1500 cap), vehicle types 0,1,3,11 with 5000 events each, local hours 4–23 with 3000 events each. The report lists coverage, per-type and per-hour counts, measured events per day, `READY`/`NOT READY` with reasons, and "about N more calendar days" (or "cannot estimate" when the measured rate is 0).

---

## 10. Machine learning: delay prediction

The training pipeline is split between `backend/scripts/train_model.py` (data access) and `backend/app/ml.py` (feature engineering, training, evaluation, persistence, prediction).

### 10.1 Objective

Predict the **expected delay in seconds** for a given route / stop / time — a regression problem. The target is `delay_events.delay_seconds` (occurred events within the delay bounds only).

### 10.2 Training data

Three sources are joined:

- **Delay events** (`delay_events`) — the labels and most features (route, stop, stop sequence, event time, vehicle type).
- **Routes** (`routes`) — supplies `route_type` (vehicle type) per route.
- **Weather** (`weather_observations`) — joined by truncating the event time to the hour and matching the hourly weather record.

`train_model.py` uses `app/services/training_data.py`, a stratified sampler over cells `(local_date, vehicle_type, local_hour)`: it counts rows per cell, finds a water-filling level L so the total stays within `TRAIN_MAX_ROWS` (150,000) and L within `TRAIN_CELL_CAP` (1500), then takes up to L rows per cell in a deterministic hash order. `TRAIN_LOOKBACK_DAYS` defaults to `EVENT_RETENTION_DAYS`. The script prints a one-line sampler summary and then the result dict. Run it with `python -m scripts.train_model` (Docker: `docker compose exec api python -m scripts.train_model`).

### 10.3 Pipeline (`train_rows`)

1. **Filter** to rows with both `delay_seconds` and `observed_at` (the event time, or the last observation time when none is known).
2. **Minimum gate:** if fewer than `MINIMUM_ROWS` (500) usable rows exist, return `{available: False, reason, sample_count}` and train nothing.
3. **Stratified sampling:** done before this function by the training sampler (no "most recent N rows" slice any more), so every day, vehicle type and hour is represented. The sort and split below happen after sampling.
4. **Chronological split:** first 80% train, last 20% validation, in time order — no shuffling. This prevents time leakage: the model learns from the past and is validated on the following period.
5. **Feature engineering** (`make_features`):
   - Categorical (one-hot): `route_id`, `stop_id`, `vehicle_type`.
   - `stop_id` cardinality is bounded to the top `MAX_STOP_CARDINALITY` (400) most frequent stops (computed from the **training** portion only); rarer stops collapse into an `"other"` bucket. This keeps the one-hot width small.
   - Cyclical time: `hour_sin/cos`, `weekday_sin/cos` (so hour 23 and hour 0 stay adjacent).
   - Calendar flags: `weekend`, `month`, `peak_hour` (07–09 and 16–18).
   - Weather (when joined): temperature, apparent temperature, precipitation, rain, snowfall, wind speed/gusts, humidity, cloud cover, weather code, plus a `weather_available` flag.
6. **Sparse encoding:** `DictVectorizer(sparse=True, float32)` produces a sparse CSR matrix (index arrays narrowed to int32). The dense one-hot matrix is never materialized — this is what keeps the full feature space affordable.
7. **Model:** `ExtraTreesRegressor(n_estimators=80, min_samples_leaf=10, max_depth=18, max_features="sqrt", n_jobs=1)`, trained directly on the sparse matrix. `n_jobs=1` avoids per-worker matrix copies.
8. **Baseline comparison:** the baseline predicts the mean of the training targets for every validation row. The model is evaluated on the validation set with MAE, RMSE, and R². `median_baseline_mae_seconds` (predicting the training median) is reported as well but does not gate publishing.
9. **Publish gate:** the model (and `evaluation.json`) are saved **only if** the model's validation MAE is lower than the baseline's. Otherwise the function returns `{available: False, reason: "Candidate did not outperform the historical mean baseline"}` and writes nothing.
10. **Artifacts:** on success, `delay_model.joblib` (model + encoder + version + the known-stops set) and `evaluation.json` (metrics plus per-route, per-vehicle-type, and per-hour breakdowns) are written to `MODEL_PATH` (`ml/artifacts`).

`MODEL_VERSION` is `delay-extra-trees-v4-stratified`.

### 10.4 Prediction (`predict`)

The prediction endpoint loads the artifact, rebuilds the same feature vector for the requested route/stop/time (bucketing unknown stops as `"other"` via the stored known-stops set), transforms it with the saved encoder, and returns the model's predicted delay in seconds. If no validated model exists, the endpoint returns HTTP 503 with the reason.

### 10.5 Reference training run

A representative run on the live database produced:

| Metric | Value |
| --- | --- |
| Model version | `delay-extra-trees-v4-stratified` |
| Training sample | up to 150,000 (stratified by local date, vehicle type and local hour; chronological split after sampling) |
| Validation rows | 30,000 |
| Model MAE | ~104.7 s |
| Baseline MAE | ~105.0 s |
| Beats baseline | yes |
| RMSE | ~405 s |
| R² | ~0.03 |
| Wall-clock | ~21 s on CPU |

**Interpretation.** The model is a valid regressor that passes the baseline gate, but its predictive power is currently modest (the MAE margin over the baseline is small and R² is low). This is a consequence of the **data**, not the method: when the collected history spans only a short, concentrated window, there is little temporal variety (hours, weekdays, weather) for the model to learn from. The way to improve it is to let the collector run longer so the history covers varied conditions, import weather over the matching window, and retrain. The pipeline is designed so that retraining on richer data widens the baseline margin without any code change.

### 10.6 Retraining

```bash
docker compose exec api python -m scripts.train_model
```

Run it periodically as history grows. The artifacts are overwritten only when a new candidate beats the baseline.

---

## 11. Configuration reference

Settings load from the project-root `.env` via Pydantic (`backend/app/core/config.py`):

| Key | Default | Meaning |
| --- | --- | --- |
| `APP_ENV` / `APP_DEBUG` | `development` / `false` | Runtime mode flags. |
| `DATABASE_URL` | PostgreSQL (SQLite for local) | SQLAlchemy connection string. |
| `BKK_API_KEY` | empty | BKK OpenData key (server-side only). |
| `BKK_BASE_URL` | BKK GTFS-RT base | Realtime feed base URL. |
| `BKK_POLL_INTERVAL_SECONDS` | 15 (min 5) | Collector polling interval. |
| `OPEN_METEO_BASE_URL` / `OPEN_METEO_ARCHIVE_URL` | Open-Meteo forecast / archive | Weather provider URLs. |
| `BUDAPEST_LATITUDE` / `BUDAPEST_LONGITUDE` | 47.4979 / 19.0402 | Weather location. |
| `TIMEZONE` | `Europe/Budapest` | Local display/calendar timezone. |
| `WEATHER_CACHE_TTL_SECONDS` | 3600 | Current-weather cache TTL. |
| `GTFS_URL` | empty | Optional default static GTFS URL. |
| `RETENTION_DAYS` | 90 (min 1) | Weather observation retention only. |
| `DELAY_MIN_SECONDS` / `DELAY_MAX_SECONDS` | −1800 / 7200 | Accepted delay range; outliers are dropped, not clamped. |
| `EVENT_RETENTION_DAYS` | 30 | `delay_events` partition retention. |
| `ROLLUP_RETENTION_DAYS` | 365 | `delay_rollup_hourly` retention. |
| `VEHICLE_POSITION_RETENTION_HOURS` | 2 | Vehicle position retention. |
| `PARTITION_AHEAD_DAYS` | 3 | Future daily partitions created. |
| `OCCURRED_GRACE_SECONDS` | 300 | Grace before an event is swept to occurred. |
| `HOUSEKEEPING_INTERVAL_SECONDS` | 600 | Housekeeping period. |
| `UPSERT_CHUNK_SIZE` | 2000 | Rows per upsert/commit. |
| `SAMPLING_RATES` | `1:1.0,0:1.0,2:1.0,109:1.0,4:1.0,11:0.5,3:0.15` | `route_type:keep_rate` pairs. |
| `SAMPLING_DEFAULT_RATE` | 0.1 | Rate for unknown vehicle type or route. |
| `SAMPLING_CELL_DAILY_CAP` | 8000 | New stop events (not trips) per (local date, vehicle type, local hour). |
| `TRAIN_MAX_ROWS` / `TRAIN_CELL_CAP` / `TRAIN_LOOKBACK_DAYS` | 150000 / 1500 / `EVENT_RETENTION_DAYS` | Training sampler limits. |
| `READY_MIN_EVENTS_PER_DAY` | 5000 | Events for a day to count as covered. |
| `READY_MIN_DAYS` / `READY_MIN_WEEKDAY_DAYS` / `READY_MIN_WEEKEND_DAYS` | 14 / 8 / 4 | Covered-day thresholds. |
| `READY_MIN_EVENTS` | 200000 | Total occurred events. |
| `READY_REQUIRED_VEHICLE_TYPES` / `READY_MIN_EVENTS_PER_TYPE` | `0,1,3,11` / 5000 | Per-type coverage. |
| `READY_REQUIRED_HOURS` / `READY_MIN_EVENTS_PER_HOUR` | `4-23` / 3000 | Per-hour coverage. |
| `DELAY_THRESHOLD_SECONDS` | 60 | On-time band half-width. |
| `MODEL_PATH` | `ml/artifacts` | Model artifact directory. |

The BKK key must never be placed in `VITE_*` (client) variables. `.env` is git-ignored.

---

## 12. Testing and quality

```bash
# Backend
cd backend && python -m pytest && ruff check app tests scripts

# Frontend
cd ../frontend && npm run typecheck && npm run lint && npm test && npm run build
```

Backend tests cover GTFS parsing/import (including the batched path), delay rules, API behavior, and the ML pipeline (minimum-rows gate, chronological split, stratified sampler, baseline-beating save/no-save paths, and prediction round-trip) using fixtures — no live credentials. The same checks run in GitHub Actions on pushes and pull requests.

---

## 13. Operational notes and limitations

- **Collector lifecycle:** the collector is its own Compose service with `restart: unless-stopped`, so it starts with `docker compose up`, restarts on failure, and survives api rebuilds and host/Docker restarts. Pause/resume it with `docker compose stop collector` / `docker compose start collector`; no manual launch is needed.
- **Persistence:** database and model live in named volumes; only `docker compose down -v` deletes them. Keep a host copy of the model with `docker compose cp api:/app/ml/artifacts ./ml/artifacts`.
- **Memory:** training on the full dataset is memory-sensitive; the sampling cap and small forest keep it within a typical Docker Desktop allocation (~8 GB). Increase the allocation to train on larger samples.
- **Disk:** the old observation table was append-only; the event table is bounded by upserts, sampling, the per-cell cap and 30-day partition retention. Check the real growth before relaxing sampling.
- **Realtime is not an archive:** history begins at the first collector run; there is no backfill of past realtime data.
- **Schedule versioning:** the static importer refreshes reference data in place; historical schedule versions are not retained.
- **Not implemented:** scheduled weather-archive collection, BKK Alerts persistence, PostGIS (plain lat/lon columns are used).
