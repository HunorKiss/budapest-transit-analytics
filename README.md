# Budapest Transit Analytics

A full-stack analytics application for official Budapest public transport data. It collects BKK GTFS-Realtime snapshots, imports the static GTFS schedule, shows live vehicle positions and observed delays, integrates Open-Meteo weather, and trains a chronological delay-prediction model. The application never fabricates vehicles, delays, or model performance: predictions become available only after a trained model beats its baseline on a held-out time window.

**Data source: BKK Zrt., CC BY 4.0.** Weather data by [Open-Meteo](https://open-meteo.com/).

For the full technical write-up (features, user guide, data, architecture, training), see [documentation.md](documentation.md).

## What it does

- **Dashboard** with six sections: Overview, Live Map, Analytics, Heatmaps, Predictions, Data Sources.
- **Realtime collector** that polls BKK vehicle positions and trip updates every 15 seconds and persists them as local history.
- **Static GTFS import** of routes, stops, trips, stop times, and service calendars.
- **Delay analytics** by line, stop, hour, and date, with date/route/type/weekday filters and sample counts.
- **Weather integration** (current + historical hourly) from Open-Meteo for Budapest.
- **Delay prediction** via a chronologically trained, baseline-gated ExtraTrees model.

## Technology

Backend: Python 3.12, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL, httpx, GTFS-Realtime protobuf, scikit-learn.
Frontend: React 18, TypeScript, Vite, Tailwind CSS, TanStack Query, Leaflet, Recharts.
Infrastructure: Docker Compose, GitHub Actions.

## Quick start (Docker Compose — recommended)

Prerequisites: Docker Desktop (allocate at least ~8 GB memory; model training is memory-sensitive on the full dataset).

```bash
cp .env.example .env          # if .env does not exist yet
# Set BKK_API_KEY in .env when you have a BKK OpenData key.

docker compose up -d --build
```

This starts four services:

- **db** — PostgreSQL (data persisted in the `transit-db` Docker volume).
- **api** — FastAPI backend (model artifacts persisted in the `model-artifacts` Docker volume).
- **collector** — the realtime ingestion worker; starts automatically with the stack and restarts on failure (`restart: unless-stopped`).
- **web** — Vite dev server for the React dashboard.

Open the dashboard at [http://localhost:5173](http://localhost:5173). API docs are at [http://localhost:8000/docs](http://localhost:8000/docs).

With no BKK key, the app starts and explains the missing data source. With a key set, the collector begins building history automatically; import the schedule and weather as below.

## Loading data

Run these from the project root with the stack running.

**1. The realtime collector runs automatically.** The `collector` service starts with `docker compose up` and keeps polling `VehiclePositions.pb` and `TripUpdates.pb` on the configured interval, restarting itself on failure. You do not need to start it manually. Check progress:

```bash
curl -s http://localhost:8000/api/v1/system/data-status
```

Pause, resume, or follow collection without touching the rest of the stack:

```bash
docker compose stop collector     # pause
docker compose start collector    # resume
docker compose logs -f collector  # follow
```

**2. Import the static GTFS schedule** (routes, stops, trips, stop times, calendars):

```bash
docker compose exec api python -m scripts.import_gtfs "https://go.bkk.hu/api/static/v1/public-gtfs/budapest_gtfs.zip"
```

The importer streams the large feed in batches, validates required files, preserves provider IDs, and prints a SHA-256 feed fingerprint. The official download URL can change; use the current one from the [BKK OpenData portal](https://opendata.bkk.hu/).

**3. Import historical hourly weather** (up to 32 days per command):

```bash
docker compose exec api python -m scripts.import_weather 2026-11-01 2026-11-13
```

Import weather for the same time window the collector is gathering delays, so weather features actually join to the observations during training.

**4. Train the delay model** once at least 500 non-null delay observations exist:

```bash
docker compose exec api python -m scripts.train_model
```

Training uses a stratified sample (by local date, vehicle type and local hour), splits train/validation by time (no leakage), and **publishes a model only if it beats the training-mean baseline**. On success it writes `delay_model.joblib` and `evaluation.json` to the `model-artifacts` volume, and the Predictions page becomes available. Verify:

```bash
curl -s http://localhost:8000/api/v1/predictions/model-status
```

## Data persistence

| Action | Database (`transit-db`) | Model (`model-artifacts`) |
| --- | --- | --- |
| `docker compose stop` / `start` | preserved | preserved |
| `docker compose down` | preserved | preserved |
| `docker compose up --build` | preserved | preserved |
| `docker compose down -v` | **deleted** | **deleted** |

Both the database and the trained model live in named Docker volumes, so they survive normal restarts and rebuilds. Only `docker compose down -v` (or removing the volumes explicitly) deletes them. A host copy of the model can be made with `docker compose cp api:/app/ml/artifacts ./ml/artifacts`.

## Local (non-Docker) development

```bash
python3.12 -m venv backend/.venv
source backend/.venv/bin/activate
pip install -r backend/requirements.lock
cd backend
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

In a second terminal:

```bash
cd frontend
npm ci
npm run dev
```

The backend reads settings from the project-root `.env` (or environment variables). The default `DATABASE_URL` uses PostgreSQL; set a SQLite URL for a dependency-free local database.

## Configuration

Settings come from the project-root `.env`. Main keys: `DATABASE_URL`, `BKK_API_KEY`, `BKK_BASE_URL`, `BKK_POLL_INTERVAL_SECONDS` (minimum 5), `DELAY_THRESHOLD_SECONDS` (default 60), `OPEN_METEO_BASE_URL`, `OPEN_METEO_ARCHIVE_URL`, `BUDAPEST_LATITUDE`/`BUDAPEST_LONGITUDE`, `TIMEZONE`, `WEATHER_CACHE_TTL_SECONDS`, `GTFS_URL`, `RETENTION_DAYS` (weather only), `MODEL_PATH`, plus the delay-storage keys listed in `.env.example`: `DELAY_MIN_SECONDS`/`DELAY_MAX_SECONDS`, `EVENT_RETENTION_DAYS` (30), `ROLLUP_RETENTION_DAYS` (365), `VEHICLE_POSITION_RETENTION_HOURS` (2), `PARTITION_AHEAD_DAYS`, `OCCURRED_GRACE_SECONDS`, `HOUSEKEEPING_INTERVAL_SECONDS`, `UPSERT_CHUNK_SIZE`, `SAMPLING_RATES`, `SAMPLING_DEFAULT_RATE`, `SAMPLING_CELL_DAILY_CAP`, `TRAIN_MAX_ROWS`, `TRAIN_CELL_CAP`, `TRAIN_LOOKBACK_DAYS` and the `READY_*` thresholds. Never place the BKK key in `VITE_*` variables. `.env` is git-ignored.

## Delay storage, readiness and training
Delays are stored as one row per stop event in `delay_events` (key: service date, trip, stop sequence). The collector upserts each event on every feed snapshot, so repeated snapshots update the same row instead of appending. Only trips selected by hash-based sampling are stored, and a per-day cap per (local date, vehicle type, local hour) cell keeps hours and vehicle types balanced. On PostgreSQL the table is partitioned by service date; partitions older than `EVENT_RETENTION_DAYS` (30) are dropped, `delay_rollup_hourly` keeps hourly aggregates for `ROLLUP_RETENTION_DAYS` (365). Analytics and training use only events that have occurred. The old `delay_observations` table is renamed to `delay_observations_legacy` by migration `0003` and is never dropped automatically.

Check whether enough data exists, then train:
```bash
docker compose exec api python -m scripts.data_readiness
docker compose exec api python -m scripts.train_model
```
Outside Docker, run `python -m scripts.data_readiness` and `python -m scripts.train_model` from `backend/`. Readiness prints `READY` or `NOT READY`, the reasons and an estimate of the extra calendar days needed. The exit code is 0 in both cases.

## API overview

- `GET /api/v1/health`
- `GET /api/v1/vehicles?line=...`
- `GET /api/v1/routes`, `/api/v1/stops`
- `GET /api/v1/analytics/overview`, `/analytics/delays`, `/analytics/delays/by-line`, `/by-stop`, `/by-hour`, `/by-date`
- `GET /api/v1/weather/current`, `/weather/history`
- `GET /api/v1/predictions/model-status`, `/predictions/delay`
- `GET /api/v1/system/data-status`

Generated docs: `/docs` and `/openapi.json`.

## Testing and quality

```bash
cd backend && python -m pytest && ruff check app tests scripts
cd ../frontend && npm run typecheck && npm run lint && npm test && npm run build
```

Tests use local fixtures and do not require provider credentials. GitHub Actions runs the same checks on pushes and pull requests.

## Data sources and attribution

- **BKK OpenData** — static GTFS and GTFS-Realtime. Attribution: **Data source: BKK Zrt., CC BY 4.0**. Keys from [https://opendata.bkk.hu/](https://opendata.bkk.hu/). The realtime endpoints are `VehiclePositions.pb` and `TripUpdates.pb` under `https://go.bkk.hu/api/query/v1/ws/gtfs-rt/full/`; the key is passed server-side only.
- **Open-Meteo** — current and historical hourly weather. See the [docs](https://open-meteo.com/en/docs) and [terms](https://open-meteo.com/en/terms). Weather data by Open-Meteo.
- **OpenStreetMap** tiles with standard OSM attribution in the map.

## Known limitations

- Prediction quality depends on how much and how varied the collected delay history is. A short collection window yields a model that only narrowly beats the mean baseline; a wider window (varied hours, weekdays, weather) improves it. Retrain periodically.
- The realtime feed is not a historical archive; local history begins at the first collector run.
- The static importer refreshes schedule reference data in place; historical schedule versioning is not retained.
- Scheduled weather archive collection is not configured; weather is imported on demand.
- BKK Alerts are not persisted; PostGIS is not used (plain latitude/longitude columns).
- Because only a sample of trips is stored, buses outside the sample show `delay_seconds: null` on the live map (`/vehicles`). Metro, tram, rail and ferry are kept in full; trolleybus at 50% and bus at 15% by default.
- With `aggregation=average`, `median_delay_seconds` is approximate (sample-weighted mean of per-hour-cell medians from the rollup); `aggregation=median` is exact.
- The hourly rollup cannot answer medians (not additive). Median aggregation, any `stop_id` filter and the `stop_id` dimension read `delay_events`, so medians only cover the last `EVENT_RETENTION_DAYS` days. Averages and percentages use the rollup and reach back up to `ROLLUP_RETENTION_DAYS`.
- A stop event counts as occurred when its reported time has passed; the stored delay is BKK's last reported value for that event, not an independent measurement.
- Delay analytics are aggregated inside the database (SQL `GROUP BY`), so memory use does not grow with table size. Medians are true medians (`percentile_cont` on PostgreSQL); the overview median previously returned the upper-middle element.
