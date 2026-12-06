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
- **Delay prediction** via a chronologically trained, baseline-gated model. ExtraTrees, XGBoost and a PyTorch neural network are compared against the mean and median delay of each line; XGBoost serves the endpoint (documentation.md §11.8). In a 4-fold cross-validation with trips kept together XGBoost reaches an MAE of 86.9 s and the neural network 87.7 s, against 96.9 s for the per-line median (documentation.md §11.9). Half of the predictions are within 48 s of the true delay; one in ten is off by more than 175 s (§11.11).

## Current state (checked on 2026-12-06)

| Item | State |
| --- | --- |
| Collected data | Five days: 2026-11-13, 11-14, 12-03, 12-04 and 12-05 until 11:30 local time. 496,277 occurred delay events, 440,130 of them usable for training (metro and ferry excluded). The collector was started again on 2026-12-06 at 14:52; that data is not in any training run yet. |
| Static schedule | 376 routes, 6,277 stops, 291,697 trips, 5,973,154 stop times. |
| Training sample | 149,909 rows, stratified over 276 cells (local date, vehicle type, local hour). |
| Served model | `delay-v6-xgboost` (depth 8, learning rate 0.03), trained 2026-12-05 12:18 UTC on a chronological 64/16/20% split. Test MAE 78.6 s against 83.7 s (per-line median) and 94.2 s (per-line mean); R² 0.04 on the test window. |
| Cross-validation (reference) | Trips kept together, 4 folds: XGBoost 86.9 ± 3.0 s, neural network 87.7 ± 3.0 s, ExtraTrees 100.4 ± 2.9 s, per-line median 96.9 ± 3.6 s, per-line mean 104.5 ± 3.3 s MAE. R² about 0.15. |
| Tests | Backend 144 passed (in the `api` image); frontend checks pass; Ruff reports 12 line-length findings (see Testing and quality). |

The test window of the served model (Friday evening and Saturday morning) has smaller delays than the rest of the data, so its MAE is not comparable with the cross-validation (documentation.md §11.8, §11.10).

## Technology

Backend: Python 3.12, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL, httpx, GTFS-Realtime protobuf, scikit-learn, XGBoost, PyTorch (training).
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

Training uses a stratified sample (by local date, vehicle type and local hour), trains ExtraTrees, XGBoost and a neural network on a time-ordered train/validation/test split (no leakage), picks the family with the lowest validation MAE (`--families` restricts the candidates, e.g. `--families xgboost`) and **publishes it only if it beats the per-line mean baseline on the test window** (each row is compared with the training mean of its own line). Metro and ferry (constant 0 delay in the BKK feed) are excluded from training and evaluation. The neural network's per-epoch loss and MAE on the training and validation sets are logged and saved to `dnn_training_log.csv`. On success it writes `delay_model.joblib`, `evaluation.json` and the training histories to the `model-artifacts` volume, and the Predictions page becomes available.

The served model was trained with `--families xgboost`. With all three families the validation-MAE rule picked the neural network on the chronological split (validation MAE 97.8 s against 101.1 s), but XGBoost had the lower test MAE (78.6 s against 79.9 s) and ranks first in every fold of the trip-grouped cross-validation. To reproduce the served model:

```bash
docker compose exec api python -m scripts.train_model --families xgboost
```

Verify:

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

On macOS `pip install -r backend/requirements.lock` fails, because the lock pins `torch==2.15.0+cpu` and `xgboost-cpu`, which are Linux/Windows builds. Use the serving install below instead (PyTorch is only needed for training).

## Local hosting from the exported data (pre-deployment check)

Verified on 2026-12-06 on macOS (Apple silicon): Homebrew PostgreSQL 16, the backend in `backend/.venv`, and the frontend as a production build, the way Vercel serves it.

**Exported data (git-ignored, never commit it):**

- `data/processed/budapest_transit.dump`: `pg_dump -Fc` of the application database without the 6 GB `delay_observations_legacy` table. The file is 71 MB and restores to about 940 MB, of which `trips` and `stop_times` are 814 MB (only the collector needs them).
- `ml/artifacts/`: every file of the `model-artifacts` volume, including the served `delay_model.joblib` and `evaluation.json`.

To refresh both from the Docker volumes (stack running):

```bash
docker compose exec -T db pg_dump -U postgres -d budapest_transit -Fc \
  --exclude-table=delay_observations_legacy > data/processed/budapest_transit.dump
docker compose cp api:/app/ml/artifacts/. ml/artifacts/
```

**One-time setup** (PostgreSQL on port 5433, because the Docker `db` uses 5432):

```bash
brew install postgresql@16 libomp
# in /opt/homebrew/var/postgresql@16/postgresql.conf set:  port = 5433
PG=/opt/homebrew/opt/postgresql@16/bin
$PG/pg_ctl -D /opt/homebrew/var/postgresql@16 -l /opt/homebrew/var/log/postgresql@16.log start
$PG/createdb -h localhost -p 5433 budapest_transit
$PG/pg_restore -h localhost -p 5433 -d budapest_transit --no-owner --no-privileges -j 4 \
  data/processed/budapest_transit.dump

# backend packages for serving (create the venv first if it does not exist: python3 -m venv backend/.venv)
grep -vE '^(torch|xgboost-cpu)==' backend/requirements.lock > /tmp/requirements-serve.txt
backend/.venv/bin/pip install -r /tmp/requirements-serve.txt xgboost==3.4.1

# frontend packages
(cd frontend && npm ci)
```

**Run** (free the ports first: `docker compose stop api web`; the Docker `db` and `collector` can keep running):

```bash
# terminal 1: API on :8000 (BKK key from .env; DATABASE_URL and MODEL_PATH override .env)
cd backend
DATABASE_URL=postgresql+psycopg://$USER@localhost:5433/budapest_transit MODEL_PATH=../ml/artifacts \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

# terminal 2: frontend production build, served on :5173 (the default CORS_ORIGINS entry)
cd frontend
VITE_API_URL=http://localhost:8000/api/v1 npm run build
npx vite preview --host 127.0.0.1 --port 5173 --strictPort

# terminal 3 (optional): collector, needed for the Live Map and "Realtime active"
cd backend
DATABASE_URL=postgresql+psycopg://$USER@localhost:5433/budapest_transit .venv/bin/python -m app.ingestion
```

Open <http://127.0.0.1:5173>. Without the local collector, the Live Map is empty and the header shows "Awaiting feed"; everything else works from the restored data. Two collectors poll BKK twice with the same key; stop the Docker one (`docker compose stop collector`) if only the local one should run.

To stop: Ctrl+C in the terminals, `$PG/pg_ctl -D /opt/homebrew/var/postgresql@16 stop`, then `docker compose start api web` to bring back the Docker dashboard.

## Deployment: API on Render, dashboard on Vercel

The online version serves the collected history and the published model, plus live vehicle positions from a **positions-only collector** that runs as a second process in the same web service (`backend/start-web-with-collector.sh`). A Render Background Worker is not available on the Free plan, and the schedule tables needed to compute delays would exceed the 1 GB Free database, so the online collector stores `VehiclePositions.pb` only: the Live Map shows vehicles with "Delay unavailable", and no new delay events are added. The Free web service sleeps after 15 minutes without visitors, and the collector sleeps with it. Rehearsed locally on 2026-12-06 with the same restore filter, a plain `postgresql://` URL, `MODEL_PATH=../ml/artifacts`, a non-local `CORS_ORIGINS` and the start script (API about 270 MB and collector about 105 MB resident on macOS).

1. **Model in the repo.** Render builds from Git, and `ml/artifacts/` is git-ignored. Add only the two files the API serves, as a deliberate exception (1.2 MB):
   ```bash
   git add -f ml/artifacts/delay_model.joblib ml/artifacts/evaluation.json
   ```
2. **Database (Render → New → Postgres):** PostgreSQL 16, region Frankfurt, plan Free. Restore from the exported dump without the schedule and live-position data (about 100 MB instead of 940 MB), using the *External Database URL*:
   ```bash
   PG=/opt/homebrew/opt/postgresql@16/bin
   $PG/pg_restore -l data/processed/budapest_transit.dump \
     | grep -vE 'TABLE DATA public (trips|stop_times|vehicle_positions) ' > /tmp/render_restore.list
   $PG/pg_restore --no-owner --no-privileges -L /tmp/render_restore.list \
     -d "<External Database URL>" data/processed/budapest_transit.dump
   ```
3. **API (Render → New → Web Service)** from this repository, branch `main`, same region, plan Free:
   - Root Directory: `backend`
   - Build Command: `pip install --upgrade pip && grep -v '^torch==' requirements.lock > /tmp/requirements-render.txt && pip install -r /tmp/requirements-render.txt` (PyTorch is only needed for training)
   - Start Command: `sh start-web-with-collector.sh` (migrations, then the API and the collector as two processes; the collector restarts if it exits). Without live positions: `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
   - Health Check Path: `/api/v1/health`
   - Environment: `PYTHON_VERSION=3.12.13`, `DATABASE_URL=<Internal Database URL>` (a plain `postgresql://` URL is rewritten to psycopg 3), `MODEL_PATH=../ml/artifacts`, `BKK_API_KEY` (used only by the collector), `COLLECT_FEEDS=VehiclePositions.pb`, `EVENT_RETENTION_DAYS=400` (keeps the November days in the overview window and stops the collector's daily cleanup from dropping them), `CORS_ORIGINS` (step 5).
   - Check: `https://<service>.onrender.com/api/v1/predictions/model-status` returns `"available": true` and `delay-v6-xgboost`.
4. **Dashboard (Vercel → Add New → Project)** from this repository: Framework Preset Vite, Root Directory `frontend`, Build Command `npm run build`, Output Directory `dist`, Environment Variable `VITE_API_URL=https://<service>.onrender.com/api/v1`. Vite builds the value in, so redeploy after changing it.
5. **CORS:** set `CORS_ORIGINS` on Render to the Vercel production domain, for example `https://<project>.vercel.app` (comma-separated, no `*`; Vercel preview URLs are not covered).

Free-plan limits ([Render docs](https://render.com/docs/free)): the web service has 0.1 CPU and 512 MB RAM and spins down after 15 minutes without traffic (about one minute to wake up); a Free database has 1 GB and expires 30 days after creation, followed by a 14-day grace period. Keep `data/processed/budapest_transit.dump` as the backup to restore from.

## Configuration

Settings come from the project-root `.env`. Main keys: `DATABASE_URL`, `CORS_ORIGINS` (comma-separated browser origins allowed to call the API), `COLLECT_FEEDS` (feeds the collector stores; default both), `BKK_API_KEY`, `BKK_BASE_URL`, `BKK_POLL_INTERVAL_SECONDS` (minimum 5), `DELAY_THRESHOLD_SECONDS` (default 60), `OPEN_METEO_BASE_URL`, `OPEN_METEO_ARCHIVE_URL`, `BUDAPEST_LATITUDE`/`BUDAPEST_LONGITUDE`, `TIMEZONE`, `WEATHER_CACHE_TTL_SECONDS`, `GTFS_URL`, `RETENTION_DAYS` (weather only), `MODEL_PATH`, plus the delay-storage keys listed in `.env.example`: `DELAY_MIN_SECONDS`/`DELAY_MAX_SECONDS`, `EVENT_RETENTION_DAYS` (30), `ROLLUP_RETENTION_DAYS` (365), `VEHICLE_POSITION_RETENTION_HOURS` (2), `PARTITION_AHEAD_DAYS`, `OCCURRED_GRACE_SECONDS`, `HOUSEKEEPING_INTERVAL_SECONDS`, `UPSERT_CHUNK_SIZE`, `SAMPLING_RATES`, `SAMPLING_DEFAULT_RATE`, `SAMPLING_CELL_DAILY_CAP`, `TRAIN_MAX_ROWS`, `TRAIN_CELL_CAP`, `TRAIN_LOOKBACK_DAYS`, `TRAIN_EXCLUDED_VEHICLE_TYPES` (default `1,4`: metro and ferry report a constant 0 delay, so they are never trained on or predicted) and the `READY_*` thresholds. Never place the BKK key in `VITE_*` variables. `.env` is git-ignored.

## Delay storage, readiness and training
Delays are stored as one row per stop event in `delay_events` (key: service date, trip, stop sequence). The collector upserts each event on every feed snapshot, so repeated snapshots update the same row instead of appending. Only trips selected by hash-based sampling are stored, and a per-day cap per (local date, vehicle type, local hour) cell keeps hours and vehicle types balanced. On PostgreSQL the table is partitioned by service date; partitions older than `EVENT_RETENTION_DAYS` (30) are dropped, `delay_rollup_hourly` keeps hourly aggregates for `ROLLUP_RETENTION_DAYS` (365). Analytics and training use only events that have occurred. The old `delay_observations` table is renamed to `delay_observations_legacy` by migration `0003` and is never dropped automatically.

Check whether enough data exists, then train:
```bash
docker compose exec api python -m scripts.data_readiness
docker compose exec api python -m scripts.train_model
```
To compare ExtraTrees, XGBoost and the neural network with 4-fold cross-validation against the per-line mean and median baselines (about 20–35 min per protocol on a laptop), run:
```bash
docker compose exec api python -m scripts.cross_validate --protocol grouped   # also: plain
```
Results are written to `cv_<protocol>.json` and the neural network's per-epoch learning curves to `cv_<protocol>_dnn_curves.csv` next to the model; the published model is not changed.

Outside Docker, run `python -m scripts.data_readiness` and `python -m scripts.train_model` from `backend/`. Readiness prints `READY` or `NOT READY`, the reasons and an estimate of the extra calendar days needed. The exit code is 0 in both cases.

## API overview

- `GET /api/v1/health`
- `GET /api/v1/vehicles?line=...`
- `GET /api/v1/routes`, `/api/v1/stops`
- `GET /api/v1/analytics/overview`, `/analytics/delays`, `/analytics/delays/by-line`, `/by-stop`, `/by-hour`, `/by-date`
- `GET /api/v1/weather/current`, `/weather/history`
- `GET /api/v1/predictions/model-status`, `/predictions/delay` (HTTP 422 for metro and ferry lines, which have no usable delay data)
- `GET /api/v1/system/data-status`

Generated docs: `/docs` and `/openapi.json`.

## Testing and quality

```bash
cd backend && python -m pytest && ruff check app tests scripts
cd ../frontend && npm run typecheck && npm run lint && npm test && npm run build
```

Tests use local fixtures and do not require provider credentials. GitHub Actions runs the same checks on pushes and pull requests.

The model tests need XGBoost and PyTorch. If the local environment does not have them, run the backend suite in the `api` image (SQLite, no live database or credentials):

```bash
docker compose run --rm --no-deps -T -w /src -v "$PWD/backend:/src" \
  -e DATABASE_URL=sqlite:////tmp/t.db api python -m pytest -q -p no:cacheprovider
```

Result on 2026-12-06: 144 passed (in a local environment without PyTorch, 16 model tests fail on import). The frontend typecheck, lint, format check, test (1 Vitest test) and build pass. `ruff check app tests scripts` reports 12 `E501` (line too long) findings in the model-comparison and cross-validation files; details in documentation.md §13.

`tests/test_api.py` starts the app with its lifespan, which connects to the `DATABASE_URL` from the project-root `.env`. Run the suite with `DATABASE_URL=sqlite:////tmp/t.db` (as in the command above) so it never touches a real database.

## Data sources and attribution

- **BKK OpenData** — static GTFS and GTFS-Realtime. Attribution: **Data source: BKK Zrt., CC BY 4.0**. Keys from [https://opendata.bkk.hu/](https://opendata.bkk.hu/). The realtime endpoints are `VehiclePositions.pb` and `TripUpdates.pb` under `https://go.bkk.hu/api/query/v1/ws/gtfs-rt/full/`; the key is passed server-side only.
- **Open-Meteo** — current and historical hourly weather. See the [docs](https://open-meteo.com/en/docs) and [terms](https://open-meteo.com/en/terms). Weather data by Open-Meteo.
- **OpenStreetMap** tiles with standard OSM attribution in the map.

## Known limitations

- The cross-validated models are about 10% better than the per-line median baseline (XGBoost 86.9 s, neural network 87.7 s, line median 96.9 s MAE) but explain little of the variation (R² about 0.15); on buses the gain is 4–6 s. Prediction quality depends on how much and how varied the collected delay history is. A short collection window yields a model that only narrowly beats the mean baseline; a wider window (varied hours, weekdays, weather) improves it. Retrain periodically.
- The training data covers only five days (two Saturdays, one of them partial, and no Sunday), and nights are thin (00–03 h: 2.4% of the usable events). No weather overlapped the collected days, so no model has used weather features yet. The cross-validation is not forward-looking: other trips of the same day are in the training folds, so the error on a new day will be higher.
- The realtime feed is not a historical archive; local history begins at the first collector run.
- The static importer refreshes schedule reference data in place; historical schedule versioning is not retained.
- Scheduled weather archive collection is not configured; weather is imported on demand.
- BKK Alerts are not persisted; PostGIS is not used (plain latitude/longitude columns).
- Because only a sample of trips is stored, buses outside the sample show `delay_seconds: null` on the live map (`/vehicles`). Metro, tram, rail and ferry are kept in full; trolleybus at 50% and bus at 15% by default.
- With `aggregation=average`, `median_delay_seconds` is approximate (sample-weighted mean of per-hour-cell medians from the rollup); `aggregation=median` is exact.
- The hourly rollup cannot answer medians (not additive). Median aggregation, any `stop_id` filter and the `stop_id` dimension read `delay_events`, so medians only cover the last `EVENT_RETENTION_DAYS` days. Averages and percentages use the rollup and reach back up to `ROLLUP_RETENTION_DAYS`.
- A stop event counts as occurred when its reported time has passed; the stored delay is BKK's last reported stop time minus the scheduled time from the static GTFS schedule (the feed has no delay field), not an independent measurement.
- Delay analytics are aggregated inside the database (SQL `GROUP BY`), so memory use does not grow with table size. Medians are true medians (`percentile_cont` on PostgreSQL); the overview median previously returned the upper-middle element.
