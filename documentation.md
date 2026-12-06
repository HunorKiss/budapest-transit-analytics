# Budapest Transit Analytics — Technical Documentation

This is the technical reference for the Budapest Transit Analytics application as implemented. It covers the project's purpose, the system structure, the technology stack, containerization, the exact way data is collected and stored, the data model, the analytics layer, the machine-learning pipeline (data selection, features, training, evaluation, prediction), configuration, operations, and known limitations.

**Attribution:** Data source: BKK Zrt., CC BY 4.0. Weather data by [Open-Meteo](https://open-meteo.com/) (see their [terms](https://open-meteo.com/en/terms)). Map tiles © OpenStreetMap contributors.

**State described here:** commit `b5343a6` plus the changes of 2026-12-06 for the Render deployment: configurable CORS origins, the `DATABASE_URL` driver rewrite, `COLLECT_FEEDS` and `backend/start-web-with-collector.sh` (§12.1). Checks run on 2026-12-06 are listed in §13. Measured figures in this document are labelled with the date and source of the measurement.

**Current state at a glance (checked on 2026-12-06)**

- **Data set used for the model:** five collection days (2026-11-13, 11-14, 12-03, 12-04 and 12-05 until 11:30 local time), 496,277 occurred delay events, 440,130 of them usable for training once metro and ferry are excluded; training sample 149,909 rows (§11.2).
- **Served model:** `delay-v6-xgboost` (`xgboost-3`: depth 8, learning rate 0.03), trained on 2026-12-05 at 12:18 UTC. Test MAE 78.6 s against 83.7 s for the per-line median and 94.2 s for the per-line mean (§11.8). `/predictions/model-status` reports it as available.
- **Reference result:** trip-grouped 4-fold cross-validation, MAE 86.9 ± 3.0 s (XGBoost) and 87.7 ± 3.0 s (neural network) against 96.9 ± 3.6 s for the per-line median (§11.9).
- **Collection:** the collector was stopped on 2026-12-05 at 11:30 and started again on 2026-12-06 at 14:52 local time. Events collected since then are not part of the training data or of the figures in this document.

## Contents

1. [Project purpose and principles](#1-project-purpose-and-principles)
2. [System overview (static description)](#2-system-overview-static-description)
3. [Technology stack](#3-technology-stack)
4. [Containerization and deployment](#4-containerization-and-deployment)
5. [Features and user guide](#5-features-and-user-guide)
6. [Data sources and attribution](#6-data-sources-and-attribution)
7. [Data collection: exact method and characteristics](#7-data-collection-exact-method-and-characteristics)
8. [Data model](#8-data-model)
9. [Analytics layer](#9-analytics-layer)
10. [API reference](#10-api-reference)
11. [Machine learning: delay prediction](#11-machine-learning-delay-prediction)
12. [Configuration reference](#12-configuration-reference)
13. [Testing and quality](#13-testing-and-quality)
14. [Operations runbook](#14-operations-runbook)
15. [Known limitations](#15-known-limitations)

---

## 1. Project purpose and principles

### 1.1 Purpose

Budapest Transit Analytics is a full-stack application that turns official Budapest public-transport data into three things:

1. **A live picture:** where vehicles are now, and how late the network is running, based on the BKK GTFS-Realtime feeds.
2. **A historical analysis:** delay statistics by line, stop, hour of day, and date, built from data that the application collects itself, because the BKK realtime feed is not an archive.
3. **A delay prediction:** an expected delay in seconds for a route, optional stop, and time, produced by a machine-learning model that is published only when it passes a validation gate.

It is built as a data-science project: it covers collection, storage design, analytics, model training and evaluation, and honest reporting of how good the result is.

### 1.2 Principles enforced in the code

- **No fabricated data.** Vehicle positions, delays, and model metrics come only from the providers or from measured evaluation. Missing delay is *unknown*, never zero. Position alone is never used to infer delay.
- **Official sources first.** BKK for transit data, Open-Meteo for weather.
- **Credentials stay on the backend.** The BKK key is read from the environment by the backend, sent only to BKK, never exposed through `VITE_*` variables, and never written to logs, the database, or error responses.
- **UTC storage, Budapest display.** All timestamps are stored in UTC. `Europe/Budapest` is used for service-day buckets, hour-of-day, weekday, and display.
- **Bounded resources.** Collection is sampled and capped, storage is partitioned with retention, imports and training stream or batch their work. The system is designed to run on a single laptop within Docker Desktop's default-sized VM.
- **Reproducible and testable.** Provider access has timeouts and validation. Tests use fixtures, not live credentials.

### 1.3 Non-goals

- No guarantee of prediction accuracy. The model quality is reported as measured (see §11.8).
- No historical backfill of realtime data: history starts when the collector first runs.
- No production deployment configuration (the frontend runs as a Vite dev server).

### 1.4 Glossary

| Term | Meaning |
| --- | --- |
| **Stop event** | One scheduled arrival/departure of one trip at one stop on one service day. Identified by `(service_date, trip_id, stop_sequence)`. |
| **Service date** | The GTFS service day of the trip (`trip.start_date` in the feed). A trip after midnight still belongs to the previous service day. |
| **Occurred** | A stop event whose reported stop time is in the past (plus a grace period). Only occurred events are used for analytics and training. |
| **Snapshot** | One download of a realtime feed. |
| **Cell** | A bucket of events by `(local date, vehicle type, local hour)`, used for quotas and for stratified training. |
| **Rollup** | The hourly aggregate table `delay_rollup_hourly`. |
| **Vehicle type** | The GTFS `route_type` of the route: 0 tram, 1 metro, 2 rail, 3 bus, 4 ferry, 11 trolleybus, 109 suburban railway (HÉV). |

---

## 2. System overview (static description)

### 2.1 Components

```
                       ┌────────────────────────── Docker Compose ───────────────────────────┐
  BKK GTFS-RT feeds    │                                                                      │
 (VehiclePositions.pb, │   ┌────────────┐   writes    ┌────────────────────────┐              │
  TripUpdates.pb) ─────┼──▶│ collector  │────────────▶│  db  (PostgreSQL 16)   │              │
                       │   │ app.ingest │             │  volume: transit-db    │              │
  Open-Meteo API ──────┼─┐ └────────────┘             └───────────▲────────────┘              │
  (weather)            │ │                                        │ reads                     │
                       │ │ ┌─────────────────────────┐            │                           │
                       │ └▶│ api  (FastAPI + Alembic)│────────────┘                           │
                       │   │ volume: model-artifacts │◀── scripts: import_gtfs, import_weather,
                       │   └───────────▲─────────────┘     train_model, data_readiness,       │
                       │               │ HTTP /api/v1      migrate_legacy_delays              │
                       │   ┌───────────┴─────────────┐                                        │
                       │   │ web (React, Vite dev)   │◀──────────── Browser :5173             │
                       │   └─────────────────────────┘                                        │
                       └──────────────────────────────────────────────────────────────────────┘
```

- **collector** is the only writer of realtime data. It is a separate process from the API on purpose: the API stays responsive and an API rebuild does not interrupt collection.
- **api** serves the dashboard, runs database migrations on start, and also hosts the one-off operator scripts (`docker compose exec api python -m scripts.<name>`).
- **db** holds all data. Static schedule data, realtime events, rollups, weather, and the ingestion audit log live in one PostgreSQL database.
- **web** is the React single-page dashboard; it only talks to the API.

### 2.2 Repository layout

```
backend/
  app/
    main.py              FastAPI app, CORS (GET only, origins from CORS_ORIGINS), router registration
    api.py               HTTP endpoints under /api/v1 (thin handlers)
    database.py          SQLAlchemy engine/session; SQLite median aggregate for tests
    models.py            ORM models (the schema in §8)
    ingestion.py         Collector loop, housekeeping, daily cleanup
    ml.py                Features, training, evaluation, model status, prediction
    core/config.py       Pydantic settings (environment / .env)
    services/
      bkk.py             BKK client and GTFS-RT normalization
      delay.py           Delay calculation and classification
      delay_store.py     Event construction, upsert, partitions, occurred sweep, rollup, pruning
      sampling.py        Per-trip sampling policy and per-cell quota tracker
      analytics.py       Overview and aggregation queries (SQL, rollup-aware)
      gtfs.py            Static GTFS import (streaming) and schedule lookup
      weather.py         Open-Meteo clients and normalization
      training_data.py   Stratified training sample from delay events
      readiness.py       "Is there enough data to train?" evaluation
  scripts/
    import_gtfs.py       Import the static GTFS ZIP
    import_weather.py    Import historical hourly weather
    train_model.py       Train and (if validated) publish the model
    data_readiness.py    Print the data readiness verdict
    migrate_legacy_delays.py  Convert the old observation table into events
  alembic/versions/      0001_initial, 0002_delay_event_timestamps, 0003_delay_events
  tests/                 pytest suite (fixtures only)
frontend/
  src/App.tsx, api.ts, types.ts, components/
docs/                    Short topic documents (architecture, database, API, ML, testing)
ml/artifacts/            Host-side copy location for model artifacts (not committed)
docker-compose.yml, .env.example, README.md, documentation.md, AGENTS.md
.github/workflows/ci.yml GitHub Actions CI
```

### 2.3 Data flow in one paragraph

The collector downloads the BKK feeds, normalizes them, drops what is unusable or outside the sample, and **upserts** one row per stop event into a daily-partitioned table (`delay_events`). A housekeeping job marks events as occurred and rebuilds an hourly rollup. The API answers dashboard requests from the rollup or the event table. The training script draws a balanced sample of occurred events, joins hourly weather, trains a model, evaluates it on a later time window, and publishes it only if it beats a baseline. The API loads the published artifact to answer prediction requests.

---

## 3. Technology stack

| Layer | Technology | Notes |
| --- | --- | --- |
| Language (backend) | Python 3.12 | Container image `python:3.12-slim`. |
| Web framework | FastAPI, Uvicorn | Versioned REST API under `/api/v1`, OpenAPI at `/docs`. |
| Settings | Pydantic Settings | Environment variables and project-root `.env`. |
| Database | PostgreSQL 16 (`postgres:16-alpine`) | SQLite is supported for local development and tests only. |
| ORM / migrations | SQLAlchemy 2, Alembic | Partitioned table created with dialect-aware DDL. |
| DB driver | psycopg 3 (`psycopg[binary]`) | |
| HTTP client | httpx | Timeouts: BKK 15 s, Open-Meteo 12–20 s, GTFS download 90 s. |
| Realtime protocol | GTFS-Realtime protobuf (`gtfs-realtime-bindings`) | |
| Machine learning | scikit-learn (`ExtraTreesRegressor`, `DictVectorizer`), XGBoost (`xgboost-cpu`), PyTorch (CPU build, training only), NumPy, joblib | pandas is a declared dependency. The image installs `libgomp1` for XGBoost and the CPU-only PyTorch wheel (no CUDA libraries). |
| Frontend | React 18, TypeScript 5.7, Vite 7 | |
| Frontend libraries | TanStack Query 5, Leaflet + react-leaflet, Recharts, Tailwind CSS 3, lucide-react | |
| Containerization | Docker, Docker Compose | Four services, two named volumes. |
| Quality tooling | pytest (+ pytest-asyncio), Ruff; ESLint, Prettier, Vitest, `tsc` | |
| CI | GitHub Actions | Backend: Ruff + pytest on Python 3.12. Frontend: typecheck, lint, format check, test, build on Node 22. |

Backend dependencies are pinned in `backend/requirements.lock`; the version ranges are in `backend/requirements.txt`.

---

## 4. Containerization and deployment

### 4.1 Services

`docker-compose.yml` defines four services:

| Service | Image / build | Command | Ports | Volumes | Restart | Depends on |
| --- | --- | --- | --- | --- | --- | --- |
| `db` | `postgres:16-alpine` | image default | `5432:5432` | `transit-db:/var/lib/postgresql/data` | — | — (health check: `pg_isready`, every 5 s, 10 retries) |
| `api` | build `./backend` | `alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000` | `8000:8000` | `model-artifacts:/app/ml/artifacts` | `unless-stopped` | `db` healthy |
| `collector` | build `./backend` (same image) | `python -m app.ingestion` | none | none | `unless-stopped` | `db` healthy |
| `web` | build `./frontend` | `npm run dev -- --host 0.0.0.0` | `5173:5173` | none | — | `api` |

Notes:

- **One backend image, two roles.** `api` and `collector` are built from the same `backend/Dockerfile`. The image copies `app/`, `scripts/`, `alembic/`, and `alembic.ini`, installs `requirements.lock`, and defaults to migrating and then starting the API. The collector overrides only the command.
- **Migrations run in the API container** on every start (`alembic upgrade head`). The collector does not migrate. If it starts before the tables exist, it logs a warning and retries every 10 seconds until `delay_events`, `delay_rollup_hourly`, `vehicle_positions`, and `ingestion_runs` exist.
- **Configuration** reaches the containers through `env_file: .env` (optional) and a `DATABASE_URL` override that points at the `db` service. `.env` is git-ignored; `.env.example` is the committed template.
- **Frontend** is the Vite development server (`VITE_API_URL=http://localhost:8000/api/v1`). It contains no secrets.
- **CORS:** the API allows `GET` only, from the origins in `CORS_ORIGINS` (default `http://localhost:5173` and `http://127.0.0.1:5173`; a trailing slash is ignored).

### 4.2 Volumes and persistence

| Volume | Holds | Survives |
| --- | --- | --- |
| `transit-db` | The entire PostgreSQL database. | `stop`, `start`, `down`, `up --build`, container recreation. |
| `model-artifacts` | `delay_model.joblib` and `evaluation.json`. | Same as above. |

Only `docker compose down -v` or removing the volumes by hand deletes them. Never use `-v` or `docker volume prune` on this project unless you intend to delete the data.

### 4.3 Resource expectations

- **Memory:** Docker Desktop's VM (about 7.7 GB in the measured setup) is enough. Observed during a live run: api about 300 MiB, collector about 190 MiB, db about 800 MiB.
- **Disk:** the database was 7.06 GB on 2026-12-03 of which 6.08 GB is the retained legacy table (§8.6). The new event storage grows slowly (§7.12). Keep tens of GB free on the host: PostgreSQL has crashed with `could not fsync ... I/O error` when the host disk was nearly full.
- **Sizing note:** the size of a BKK TripUpdates snapshot depends on the time of day. Over the 5,192 cycles of the collector log (2026-12-03 11:24 UTC to 2026-12-05 10:30 UTC) a snapshot held 3,332–149,002 stop-time updates (median 62,824); in the afternoon it is about 120,000–140,000 (122,626–138,364 over 77 cycles on 2026-12-04). The collector is designed around the peak volume, see §7.

### 4.4 Start, stop, rebuild

```bash
docker compose up -d --build        # first start, or after code changes
docker compose ps                   # status
docker compose stop collector       # pause collection only
docker compose start collector      # resume
docker compose logs -f collector    # follow collector activity
docker compose up -d --build api collector   # rebuild after backend changes
```

On macOS, make sure Docker Desktop is running (`open -a Docker`) and that the active Docker context is the one that owns the volumes (`docker context ls`; the project uses `desktop-linux`).

### 4.5 Troubleshooting seen in practice

| Symptom | Cause | Fix |
| --- | --- | --- |
| `api` or `collector` in a restart loop with `failed to resolve host 'db'` right after Docker starts | Docker's network was not ready when the container started | `docker compose up -d --force-recreate --no-deps api` (data is untouched) |
| Dashboard shows "API unavailable" | `api` container not running or exited | `docker compose ps`; check `docker inspect <container> --format '{{.State.OOMKilled}}'` and `docker compose logs api` |
| Commands appear to hang, or hit an empty database | The Docker CLI points at a different engine (for example Colima) | `docker context use desktop-linux` |
| PostgreSQL `PANIC: could not fsync ... I/O error`, or index "contains unexpected zero page" | Host disk full or Docker VM filesystem fault | Free host disk space, restart Docker Desktop, `REINDEX` the affected index |
| Exit code 137 | Out of memory kill | See `docker inspect ... OOMKilled`; the heavy operations in this project are already streamed or bounded, so investigate what ran |
| Few or no observations for the early morning hours | The machine slept or Docker was not running | Keep the host awake while collecting (for example `caffeinate -dims` on macOS) |

---

## 5. Features and user guide

### 5.1 Dashboard sections

Implemented in `frontend/src/App.tsx`. A sidebar opens the six pages; the header shows the date and whether realtime data is arriving ("Realtime active" or "Awaiting feed"). Data refreshes through TanStack Query: vehicle positions every 15 seconds, statistics and system status every 30 seconds, routes, stops, weather, and model status every 5 minutes. All times are Budapest local time, and an empty state is shown instead of placeholder values.

| Section | What it shows |
| --- | --- |
| **Overview** | Four cards: vehicles on the move (position in the last 2 minutes), average delay, share of delayed services, and the number of delay observations (event retention window, 30 days). Below them a live map preview (*Explore map*), *Lines to watch* (the five lines with the highest average delay and their observation counts; *View all* opens Analytics), the collection status with the latest vehicle timestamp, and the current Budapest temperature. Banners explain an unreachable API or a missing BKK key. |
| **Live Map** | Leaflet/OpenStreetMap map with every GTFS stop and the latest position per vehicle from the last 10 minutes, coloured by vehicle type. Filters: line and vehicle type. A popup per vehicle shows line, type, vehicle and trip id, the position time, and the delay, or "Delay unavailable" when the trip is not in the stored sample. Metro never appears, because the BKK position feed contains no metro vehicles (§15). A labelled empty state appears when no vehicles are available. |
| **Analytics** | Filter bar: date range (last 7, 30 or 90 days, or all data), line (search box), vehicle type, weekday, and average vs. median. Four cards summarise the selection (observed lines, delay records, highest line delay, its median). A bar chart ranks the 12 lines with the highest delay; clicking a bar opens a table of that line's 100 most recent stored events (time, stop, trip, delay). A line chart shows the daily trend. Every value carries its sample count. |
| **Heatmaps** | The same filter bar drives three views: delay by line (14 lines, bar length and sample count), delay by stop on a map (marker colour by the ±60 s rule, marker size by the number of observations, the six most delayed stops listed), and a 24-hour chart of delay by Budapest-local hour. |
| **Predictions** | Model status (`MODEL EVALUATED` / `MODEL NOT READY`) with the evaluation metrics, and a form (line, optional stop, time) that requests a prediction. Metro and ferry lines are not offered. The result shows the estimated delay, the temperature used, the model version, and the issue time. The button is disabled while no validated model exists. |
| **Data Sources** | BKK key status (the key itself is never shown), realtime freshness, the latest ingestion runs with status and record count, the Open-Meteo variables, and attribution. |

Vehicles whose trip is not in the collected sample show "Delay unavailable" on the map (see §7.6).

### 5.2 Operator workflow

All commands run from the project root with the stack up.

1. **Start the stack:** `docker compose up -d --build`. The collector starts automatically and begins building history as soon as `BKK_API_KEY` is set.
2. **Import the static schedule (once, repeat when BKK publishes a new feed):**
   ```bash
   docker compose exec api python -m scripts.import_gtfs "https://go.bkk.hu/api/static/v1/public-gtfs/budapest_gtfs.zip"
   ```
3. **Import weather for the collection window** (at most 32 days per call; weather older than `RETENTION_DAYS` is deleted by the daily cleanup, so import recent dates):
   ```bash
   docker compose exec api python -m scripts.import_weather 2026-11-13 2026-12-03
   ```
4. **Check whether there is enough data:**
   ```bash
   docker compose exec api python -m scripts.data_readiness
   ```
5. **Train** when the verdict is `READY`:
   ```bash
   docker compose exec api python -m scripts.train_model
   ```
6. **Verify the result:** `curl -s http://localhost:8000/api/v1/predictions/model-status`.

Open the dashboard at <http://localhost:5173> and the interactive API docs at <http://localhost:8000/docs>.

---

## 6. Data sources and attribution

| Source | Used for | Access |
| --- | --- | --- |
| **BKK OpenData, GTFS static** | Routes, stops, trips, stop times, calendar exceptions. | Public ZIP download, no key. |
| **BKK OpenData, GTFS-Realtime** | `VehiclePositions.pb` and `TripUpdates.pb` under `https://go.bkk.hu/api/query/v1/ws/gtfs-rt/full/`. | API key, sent server-side as the `key` query parameter. Obtain one at <https://opendata.bkk.hu/>. |
| **Open-Meteo** | Current/forecast hourly weather (`/v1/forecast`) and historical hourly archive (`/v1/archive`) for Budapest (47.4979, 19.0402). | Free API, no key. |
| **OpenStreetMap** | Map tiles in the Leaflet view. | Standard OSM attribution in the map. |

Required attribution is shown in the UI footer: "Data source: BKK Zrt., CC BY 4.0" and "Weather data by Open-Meteo". The BKK `Alerts.pb` feed is supported by the client but not persisted.

---

## 7. Data collection: exact method and characteristics

The collector is `backend/app/ingestion.py`, run as `python -m app.ingestion` by the `collector` service.

### 7.1 Collector loop

1. On start, wait until the required tables exist (retry every 10 s).
2. Repeat forever:
   1. If `HOUSEKEEPING_INTERVAL_SECONDS` (600) have passed, run **housekeeping** (§7.9).
   2. If 24 hours have passed (also on the first iteration), run the **daily cleanup** (§7.10).
   3. Run one **collection cycle**: download and store `VehiclePositions.pb`, then `TripUpdates.pb` (§7.2–7.8), limited to the feeds in `COLLECT_FEEDS` (default: both).
   4. Sleep `BKK_POLL_INTERVAL_SECONDS` (15; minimum 5).

The sleep is added after the cycle, so the effective period is processing time plus 15 s. Measured on 2026-12-03 and 2026-12-04: a TripUpdates cycle takes about 22 s at 22,000 stored rows (late morning) and 28–29 s at 28,000 rows (afternoon), giving 40–45 s between TripUpdates snapshots. Cycle times rose to 33–37 s while three cross-validation trainings were using the CPU, so they depend on the load of the machine. Over the whole collector log of 2026-12-04 and 2026-12-05 (gaps longer than 10 minutes excluded) the median time between two TripUpdates snapshots was 26 s (10th–90th percentile 17–43 s), because the snapshots are much smaller at night and in the morning (§4.3).

Each feed in each cycle gets one row in `ingestion_runs` (`running` → `success` or `failed`, with the stored record count). Failures store only the exception *type* (for example `ConnectTimeout`), never a URL or message, because the key travels in the URL query string. The `httpx` logger is set to `WARNING` for the same reason. An unexpected error in housekeeping or cleanup is logged and does not stop the loop. During BKK network outages the collector keeps running, logs failed runs, and resumes by itself.

### 7.2 Downloading a feed (`BkkClient`)

- `GET {BKK_BASE_URL}/{feed}?key=<BKK_API_KEY>` with a 15 s timeout.
- Only `VehiclePositions.pb`, `TripUpdates.pb`, and `Alerts.pb` are accepted feed names.
- The response must be at most 25 MB; it is parsed as a GTFS-Realtime `FeedMessage` (protobuf).
- A missing key raises a configuration error; no request is sent.

### 7.3 Vehicle positions

`normalize_vehicle_feed` keeps entities that have a `vehicle` and a `position`. Fields: vehicle id, trip id, route id, latitude, longitude, bearing, speed, and `observed_at` = the vehicle's own timestamp (or the download time if absent).

Rows are inserted in chunks of 1,000 with `ON CONFLICT (vehicle_id, observed_at) DO NOTHING`, so repeated snapshots do not duplicate positions. Positions older than `VEHICLE_POSITION_RETENTION_HOURS` (2) are deleted in batches of 50,000 during housekeeping, because the live map needs only the last 10 minutes. Measured on 2026-12-04: about 1,300 positions per cycle (1,134–1,490) and about 0.4 s per cycle. Over the 5,195 VehiclePositions cycles of the collector log (2026-12-03 to 2026-12-05) a cycle stored 11–1,616 positions (median 708), depending on the time of day.

### 7.4 Trip updates: normalization

`normalize_trip_updates` produces one dictionary per `stop_time_update` of every trip update:

| Output field | Source in the feed |
| --- | --- |
| `trip_id`, `route_id` | `trip_update.trip` |
| `stop_id`, `stop_sequence` | the stop time update |
| `delay_seconds` | `departure.delay` if present, else `arrival.delay`, else none. **In practice always none:** none of the 138,264 rows of the snapshot of 2026-12-04 and none of the 93,023 rows of a snapshot of 2026-12-05 carried a delay field |
| `event_timestamp` | `departure.time` if present, else `arrival.time`, else none |
| `service_date` | `trip.start_date` (`YYYYMMDD`) |
| `observed_at` | the trip update's own `timestamp`, or the download time if absent |

An afternoon TripUpdates snapshot holds 120,000–140,000 such rows (138,264 in the snapshot of 2026-12-04, 14:50 local time); over a whole day the size ranges from about 3,000 to 149,000 (§4.3). By vehicle type, the 93,700 rows of a snapshot of 2026-12-05 (12:12) were 71.0% bus, 16.8% tram, 6.8% trolleybus, 3.3% metro and 0.8% HÉV (ferry below 0.05%). Many describe *future* stops of running trips: BKK keeps predicting the delay for upcoming stops, so for those rows the delay is BKK's prediction at the time of the snapshot.

**What the two feeds contain (snapshots of 2026-12-04, 13:56 UTC; GTFS-Realtime 1.0, FULL_DATASET).**
- **VehiclePositions.pb:** 1,504 entities, each with one `vehicle`. Present in every entity: `position` (latitude, longitude; bearing 98.9%, speed 98.8%), `timestamp` (median age 7 s, maximum 278 s against the feed header), `current_status`, `vehicle.id`, `license_plate`, `wheelchair_accessible`. Present in 95.2%: `trip` (`trip_id`, `route_id`, `start_date`, `schedule_relationship`), `current_stop_sequence`, `stop_id`, `vehicle.label` (the destination text). The other 4.8% are vehicles without a trip. `congestion_level` appears in 0.6%. **Used:** vehicle id, trip id, route id, latitude, longitude, bearing, speed, timestamp. **Ignored:** label, license plate, current stop, status, congestion, accessibility.
- **TripUpdates.pb:** 6,859 entities, 6,833 of them `trip_update`s (the other 26 are not analysed). Each has `trip` (`trip_id`, `route_id`, `start_date`, `schedule_relationship`), `timestamp`, a `vehicle` descriptor with only the wheelchair flag, and `trip_properties.shape_id`; 6,738 have `stop_time_update`s: 140,171 in total, about 20.5 per trip. Every stop-time update has `stop_id`, `stop_sequence`, `arrival.time` and `departure.time` (absolute UNIX times); about 85% also carry `uncertainty`. **No update carries a `delay` field.** 64,121 of the times lie before the snapshot time (stops already passed) and 76,050 after it (predictions for upcoming stops).
- **Stop-level `schedule_relationship`** (not read by the collector): `SCHEDULED` (real-time information) on 82,523 rows (58.9%), `NO_DATA` on 57,619 (41.1%), `SKIPPED` on 29. At trip level `ADDED` trips (not in the static schedule) cover 597 rows. (The counts by vehicle type and the `ADDED` count come from a second snapshot a few minutes later, 140,725 rows.) **Every metro row (5,307 of 5,307) and every ferry row (16 of 16) is `NO_DATA`**: BKK has no real-time information for them and publishes the timetable time, so the computed delay is exactly 0. This is the reason for the constant 0 of §11.1. For buses 39.8% of the rows are `NO_DATA`, for trams 37.1%, trolleybuses 41.3% and HÉV 11.2%.
- **Effect of the unread `NO_DATA` flag.** In a random sample of 1,500 matched `NO_DATA` rows 96.9% had a computed delay of exactly 0, against 3.4% of `SCHEDULED` rows (median 87 s, mean 134 s for those). In the stored occurred events of buses, trams, trolleybuses and HÉV the share of exact zeros is only 0.8–3.1% (about 2.5% overall), which is what real data would give, so `NO_DATA` rows do not seem to reach the stored events in a relevant number (probably because their stops are in the future and the events are replaced when real data arrive, or are not stored as occurred). The flag is nevertheless neither stored nor filtered, so this is an assumption supported by the zero share, not a verified guarantee. The 29 `SKIPPED` rows per snapshot are processed like normal rows.
- **Rows without a schedule match.** On 2026-12-04 about 44% of the sampled rows of a snapshot had no matching static-schedule stop time and were dropped as `null_delay` (22,229 against 28,420 written in one cycle). The main cause is that the trip is not in the imported static schedule: of 7,035 trip updates in a snapshot (14:19 UTC) 5,084 (72.3%) were in `trips` (metro 100%, HÉV 100%, ferry 100%, bus 76%, trolleybus 70%, tram 46%). The others include trips with 13-digit ids such as `1796380757387` and some `D…` ids. Re-importing the current BKK GTFS ZIP would probably raise the match rate; this was not tried.

### 7.5 Trip updates: from row to stored event

For every normalized row, in this order (`ingestion._store_delay_events` and `delay_store.build_event`):

1. **Key check.** Rows without `trip_id`, `stop_sequence`, or a parseable service date are skipped and counted as `missing_key`. No date or key is ever invented.
2. **Vehicle type.** Looked up from `routes.route_type` through the route id (`NULL` if the route is unknown to the imported schedule).
3. **Trip sampling** (§7.6). Rows of non-sampled trips are skipped (`unsampled`).
4. **Outlier check on a reported delay.** If the feed gave a delay outside `[DELAY_MIN_SECONDS, DELAY_MAX_SECONDS]` (default −1800 … +7200 s), the row is skipped (`outlier`). Delays are dropped, never clamped.
5. **Quota gate** (§7.7). A *new* event in a full cell is skipped (`quota`). Events outside the partition window are skipped (`no_partition`).
6. **Delay value.**
   - If the feed reported a delay, use it (this branch exists in the code, but the feed currently supplies no delay field).
   - Else, if the feed gave an event time (**the case for every stored event**), look up the scheduled time in the imported GTFS schedule (`scheduled_stop_timestamp`) and compute `delay = event time − scheduled time`. The lookup runs only for sampled rows without a reported delay.
   - Else the delay is **unknown** and the row is skipped (`null_delay`). Unknown is never stored as zero.
   - A computed delay is range-checked again.
7. **Scheduled timestamp.** The matched schedule time, or `event_timestamp − delay` when the feed gave the delay.
8. **Bucket fields.** `local_date`, `local_hour`, and `local_weekday` (Monday = 0) are computed in `Europe/Budapest` from the *event time*, or from `observed_at` if there is no event time.
9. **Occurred flag.** `occurred = event_timestamp <= observed_at` at the moment of insertion.

The skip counts are logged once per feed: `Collected TripUpdates.pb: stored=… skipped={…}`.

**Definitions used above (exact).**
- **`service_date`:** the operating day of the trip, from `trip_update.trip.start_date` (`YYYYMMDD`). A trip that starts at 23:30 and runs past midnight keeps the service date of the day it started; its scheduled times after midnight are written as hours ≥ 24 in GTFS (56,281 of the 5,973,154 `stop_times` rows are after midnight; the largest is 29.7 h). It is the partition key and part of the primary key. It can differ from `local_date`, which comes from the event time.
- **`event_timestamp` (event time):** the absolute time (UNIX seconds, stored as UTC) in the stop-time update: `departure.time`, else `arrival.time`. The feed does not say whether it is a measurement or a prediction; for a stop already passed it is BKK's last value.
- **`observed_at`:** `trip_update.timestamp`, the moment BKK produced that trip update (the download time if the field is absent). `first_observed_at` and `last_observed_at` are the first and latest `observed_at` of the event; `update_count` counts the snapshots that touched it (158 for one example event on 2026-12-04).
- **`scheduled_timestamp`:** Europe/Budapest midnight of `service_date` plus `departure_seconds` (else `arrival_seconds`) of the matching `stop_times` row, converted to UTC. The match is by `trip_id` and `stop_sequence` (`stop_id` only if the feed has no sequence). The service day must have an `exception_type = 1` row in `calendar_dates`; BKK has no weekly `calendar` rows, so a day without an added exception does not resolve. GTFS defines times relative to noon minus 12 h, which differs from local midnight by one hour on the two daylight-saving transition days of a year; the code uses local midnight.
- **`delay_seconds`:** `int(event_timestamp − scheduled_timestamp)` in seconds, positive = late. If the feed ever supplies `departure.delay` or `arrival.delay`, that value is used instead.
- **`occurred`:** true if `event_timestamp <= observed_at` when first written, or later when the event time is more than `OCCURRED_GRACE_SECONDS` (300 s) in the past.
- **`local_date`, `local_hour`, `local_weekday`:** Europe/Budapest, from the event time.

**Worked example (2026-12-04, bus line 0300, trip `D242065531`, stop sequence 20).** Feed: `start_date = 20261204`, `departure.time = 1796391675` (13:41:15 UTC), `trip_update.timestamp = 1796393382` (14:09:42 UTC), no delay field. GTFS: `trips.service_id = D24206APPSzN-181`; `calendar_dates` has `exception_type = 1` for 2026-12-04; `stop_times` has `departure_seconds = 52800` (14:40:00). Scheduled time = 2026-12-03 23:00:00 UTC (Budapest midnight) + 52,800 s = 2026-12-04 13:40:00 UTC. Delay = 13:41:15 − 13:40:00 = **75 s**. The event is `occurred` (13:41:15 ≤ 14:09:42), `local_date = 2026-12-04`, `local_hour = 14`, `local_weekday = 4` (Friday). The stored row had exactly these values.

### 7.6 Trip sampling (vehicle-type balance)

Buses are 71% of the stop-time updates of a TripUpdates snapshot (§7.4), so storing every trip would make buses dominate the data. Each trip is kept or dropped as a whole, deterministically:

```
keep(trip) = blake2b(trip_id) / 2^64  <  rate(vehicle_type)
```

`blake2b` is used instead of Python's `hash()` because the latter is salted per process. As a result a sampled trip is kept in *every* snapshot, so its events keep updating and are not stored half-way.

Default rates (`SAMPLING_RATES`, `route_type:rate`): metro (1), tram (0), rail (2), suburban rail (109), ferry (4) = **1.0**; trolleybus (11) = **0.5**; bus (3) = **0.15**. Vehicle types that are not listed, and trips with no known type, use `SAMPLING_DEFAULT_RATE` (0.1).

Consequences:

- Per-line statistics for buses come from about 15% of bus trips; a line's sample size is correspondingly smaller.
- The live map shows `delay_seconds: null` for vehicles whose trip is not sampled, because `/vehicles` reads delays from `delay_events`.

### 7.7 Quotas (time-of-day balance)

To stop busy hours from filling the storage while quiet hours stay thin, new events are capped per cell `(local_date, vehicle_type, local_hour)` at `SAMPLING_CELL_DAILY_CAP` (default 8,000). The tracker is seeded each cycle with the stored count per cell for the last two days and with the keys of events already stored for the trips in the snapshot. An event that is already stored is always admitted so it can keep updating; only *new* events are refused when their cell is full. The cap counts stop events, not trips.

### 7.8 Upsert semantics

Events are written with one `INSERT … ON CONFLICT (service_date, trip_id, stop_sequence) DO UPDATE` per chunk of `UPSERT_CHUNK_SIZE` (2,000), committing after each chunk so no transaction is huge.

On conflict:

- `delay_seconds`, `event_timestamp`, `scheduled_timestamp`, `route_id`, `stop_id`, `vehicle_type`, `last_observed_at`, and the local bucket fields are overwritten by the newer snapshot, but only if the incoming `last_observed_at` is not older than the stored one (out-of-order guard).
- `update_count` is incremented.
- `occurred` is OR-ed: it can switch to true and never back.
- `first_observed_at` is kept from the first insert.

Within one chunk, repeated keys are collapsed first (the newest observation wins), because PostgreSQL rejects an upsert that touches the same row twice.

The result is **one row per stop event**, whose event time converges to BKK's last reported stop time. All 394,852 stored events checked on 2026-12-04, and all 506,397 events of the five collection days (occurred or not, local dates 2026-11-13 to 2026-12-05, checked on 2026-12-06), have a scheduled time and `delay_seconds = event_timestamp − scheduled_timestamp`: the delay is computed from BKK's reported stop time and the static GTFS schedule, because the feed gives no delay field. It is BKK's final report, not an independent measurement of the true arrival time.

### 7.9 Housekeeping (every `HOUSEKEEPING_INTERVAL_SECONDS`, default 600 s)

1. **Partitions:** create daily partitions of `delay_events` for `today − 2` through `today + PARTITION_AHEAD_DAYS` (default 3). Events whose service date has no partition are skipped.
2. **Occurred sweep:** mark events with `event_timestamp <= now − OCCURRED_GRACE_SECONDS` (300 s) as occurred, for service dates from `today − 2`. After the grace period the stored delay is treated as final.
3. **Rollup refresh:** rebuild `delay_rollup_hourly` for today and the two previous local dates (the days the sweep can still change). Each date is deleted and re-inserted in one transaction, so it is idempotent.
4. **Live positions:** delete `vehicle_positions` older than `VEHICLE_POSITION_RETENTION_HOURS`.

### 7.10 Daily cleanup (first iteration, then every 24 h)

- Drop `delay_events` partitions whose day is older than `EVENT_RETENTION_DAYS` (30). Dropping a partition returns the space immediately, unlike a bulk `DELETE`.
- Delete `delay_rollup_hourly` rows older than `ROLLUP_RETENTION_DAYS` (365).
- Delete `weather_observations` older than `RETENTION_DAYS` (90).

### 7.11 Static GTFS schedule import

`python -m scripts.import_gtfs <url>` (`app/services/gtfs.py`):

- Streams the ZIP download to a temporary file while computing a SHA-256 fingerprint, so the compressed feed is never held in memory. The temporary file is removed afterwards.
- Requires `routes.txt`, `stops.txt`, `trips.txt`, and `stop_times.txt`; `calendar.txt` and `calendar_dates.txt` are optional. Required files are validated *before* anything is deleted.
- Reads each CSV row by row (`csv.DictReader` over the ZIP member) and inserts through `bulk_insert_mappings` in batches of 5,000 rows. The BKK feed has about 6.0 million `stop_times` rows (about 474 MB uncompressed); the import completes without memory pressure.
- Replaces the schedule tables in one transaction in foreign-key-safe order (`stop_times`, `trips`, `calendar_exceptions`, `calendar_services`, `stops`, `routes`). Provider ids are preserved. After-midnight times (hours ≥ 24) are stored as seconds since midnight.
- Prints a summary and the feed fingerprint. The last import reported 376 routes, 6,277 stops, 291,697 trips, 5,973,154 stop times, 13,298 calendar exceptions, and **0 calendar services**: the BKK feed provides `calendar_dates.txt` only, so service days are defined entirely by "added" exceptions.
- `shapes.txt`, `agency.txt`, `feed_info.txt`, `pathways.txt`, and `translations.txt` are ignored.

### 7.12 Historical weather import

`python -m scripts.import_weather <start> <end>` downloads the hourly archive for Budapest from Open-Meteo (at most 32 days per call), converts the local naive timestamps to UTC, and upserts into `weather_observations` keyed by `(location_key, observed_at)`.

Fields: temperature, apparent temperature, precipitation, rain, snowfall, wind speed, wind gusts, relative humidity, cloud cover, weather code. Weather is imported **on demand**; nothing imports it automatically (see §15).

### 7.13 Legacy data migration

Before the storage redesign, the collector appended every feed row to `delay_observations` (about 100 million rows and about 14 GB per day). Migration `0003` renamed that table to `delay_observations_legacy` and created the new structures. `python -m scripts.migrate_legacy_delays [--table …] [--since …] [--until …] [--window-minutes 60] [--dry-run]` converts the usable legacy rows into events: non-null delay, in range, already occurred, and kept by the sampling policy. Legacy rows never stored a service date, so it is approximated as the Budapest-local date of `event_timestamp − 3 h`. The migration is resumable and idempotent. The legacy table is retained and is not dropped automatically.

### 7.14 Measured characteristics (live run, 2026-12-03)

| Measure | Before the redesign (append-only) | After (upserted, sampled, capped) |
| --- | --- | --- |
| Rows written per TripUpdates cycle | about 105,000 (all inserts) | about 22,000 (upserts; mostly updates of existing events) |
| TripUpdates cycle duration | about 60 s | about 22 s |
| Interval between TripUpdates snapshots | about 83 s | about 40 s |
| Database growth | about 14 GB/day | 31–49 MB per collected day including indexes (partitions of 2026-11-13, 12-03 and 12-04, measured on 2026-12-05 with `pg_total_relation_size`; 0.014 GB/day was an early measurement, and an earlier figure of 45–53 MB counted the indexes twice) |
| New events at the midday peak | — | about 145 per minute |
| Event row size | — | about 261 bytes per event including indexes (52 MB for 201,000 events) |
| Analytics endpoint latency | 13–48 s | 0.004–0.29 s on 2026-12-03 (342,004 events); 0.004–0.43 s on 2026-12-04 (378,728 events); 0.005–0.51 s on 2026-12-05 (496,277 events, collection stopped), see §9.2 |

Migration result: 45,541,816 legacy rows were read, 7,237,298 usable rows kept, and they collapsed to **173,890 distinct events**. The legacy table (6,082 MB) was not dropped.

At steady state the event table is bounded by retention: about 30 days of partitions, estimated at roughly 1.6 GB.

---

## 8. Data model

Timestamps are `timestamptz` stored in UTC. `local_*` columns are Budapest-local derived values stored for indexing and bucketing. Schema changes are managed by Alembic (`0001_initial`, `0002_delay_event_timestamps`, `0003_delay_events`).

### 8.1 Realtime tables

**`delay_events`**: one row per stop event; the training and analytics source.

| Column | Type | Meaning |
| --- | --- | --- |
| `service_date` | date, PK | GTFS service day; the **partition key** (`PARTITION BY RANGE (service_date)` on PostgreSQL, daily partitions `delay_events_pYYYYMMDD`) |
| `trip_id` | varchar(120), PK | |
| `stop_sequence` | int, PK | |
| `route_id`, `stop_id` | varchar | |
| `vehicle_type` | smallint, nullable | GTFS `route_type` at collection time |
| `delay_seconds` | int, **not null** | Seconds late (positive) or early (negative). Unknown delays are never stored. |
| `event_timestamp` | timestamptz, nullable | Reported stop time |
| `scheduled_timestamp` | timestamptz, nullable | Scheduled stop time |
| `first_observed_at`, `last_observed_at` | timestamptz | First and latest snapshot that reported the event |
| `update_count` | int | Number of snapshots merged into the row |
| `occurred` | boolean | Whether the stop time has passed (plus grace) |
| `local_date`, `local_hour`, `local_weekday` | date, smallint, smallint | Budapest-local bucket of the event time (weekday: Monday = 0) |

Indexes: `(local_date, vehicle_type, local_hour)`, `(stop_id, local_date)`, and a partial index on `event_timestamp` where `NOT occurred` (used by the occurred sweep). Because the partition key is part of the primary key, upserts and uniqueness work across the partitioned table.

**`delay_rollup_hourly`**: hourly aggregate of *occurred* events.

| Column | Meaning |
| --- | --- |
| PK `(local_date, local_hour, route_id, vehicle_type)` | `route_id` is `'unknown'` and `vehicle_type` is `-1` when missing |
| `local_weekday` | |
| `sample_count`, `delay_sum`, `delay_max`, `delay_min` | Count, sum, maximum, and minimum of the delay |
| `on_time_count`, `delayed_count` | Counts within ±`DELAY_THRESHOLD_SECONDS` and above it |
| `median_seconds` | Median of the cell (`percentile_cont(0.5)`) |

**`vehicle_positions`**: latest positions for the live map. Unique `(vehicle_id, observed_at)`, index on `observed_at`. Retention: 2 hours.

**`ingestion_runs`**: audit log, one row per feed per cycle: `source`, `started_at`, `finished_at`, `status`, `records_count`, `error_summary` (exception type only).

### 8.2 Static schedule tables

| Table | Key | Notes |
| --- | --- | --- |
| `routes` | `route_id` | `short_name`, `long_name`, `route_type` |
| `stops` | `stop_id` | `name`, `latitude`, `longitude` (plain columns, no PostGIS) |
| `trips` | `trip_id` | `route_id`, `service_id`, `headsign` |
| `stop_times` | `id`; unique `(trip_id, stop_sequence)` | `stop_id`, `arrival_seconds`, `departure_seconds` (can exceed 86,400) |
| `calendar_services` | `service_id` | Weekday flags and the validity range (empty for the BKK feed) |
| `calendar_exceptions` | `id`; unique `(service_id, service_date)` | `exception_type` 1 = added, 2 = removed |

### 8.3 Weather

`weather_observations`: unique `(location_key, observed_at)`, one row per hour with the ten weather fields listed in §7.12.

### 8.4 Delay semantics

Defined in `app/services/delay.py` and applied identically by the collector, analytics, and tests:

- An explicit feed delay is used first. Otherwise `delay = actual − scheduled` only when both times are known. Otherwise the delay is `None` (unknown).
- Classification uses `DELAY_THRESHOLD_SECONDS` (default 60): below −60 s is **early**, above +60 s is **delayed**, in between is **on time**, `None` is **unknown**.
- The analytics percentages follow the same rule: *on time* is `−threshold ≤ delay ≤ +threshold`, *delayed* is `delay > threshold`. Early events are neither.

### 8.5 Time handling

Storage is UTC. A stop event's hour, weekday, and date are the Budapest-local values of its event time. A date filter such as `start_date` means the local day: `00:00:00` to `23:59:59.999999` in `Europe/Budapest`, converted to UTC for raw-timestamp queries and compared directly against `local_date` for event and rollup queries.

### 8.6 Legacy table

`delay_observations_legacy` (6,082 MB, 45,541,816 rows on 2026-12-03) has no ORM model. It exists only so the migration can be re-run and so no data is lost by the redesign. Once the converted events are accepted, it can be removed:

```bash
docker compose exec db psql -U postgres -d budapest_transit -c "DROP TABLE delay_observations_legacy;"
```

This frees about 6 GB. It is irreversible.

---

## 9. Analytics layer

`app/services/analytics.py` computes everything inside the database and returns only small aggregated result sets, so memory use does not depend on table size.

### 9.1 Where an answer comes from

| Request | Source |
| --- | --- |
| Average, on-time %, delayed %, maximum, counts by line, hour, or date, without a stop filter | `delay_rollup_hourly` |
| Any request with `aggregation=median` | `delay_events` (occurred only) |
| Any request with a `stop_id` filter, or grouped by stop | `delay_events` (the rollup has no stop column) |
| `overview`: count, average, delayed % | rollup; the median comes from `delay_events` |

Medians are not additive, which is why median requests read events and therefore cover only the event retention window (30 days).

### 9.2 Accuracy notes

- With `aggregation=average`, the `median_delay_seconds` field is **approximate**: it is the sample-weighted mean of the per-hour-cell medians stored in the rollup (the average if no cell has a median). `aggregation=median` returns the exact median.
- `overview` counts and averages cover the retention window of the events (`today − EVENT_RETENTION_DAYS` onward).
- Only occurred events are aggregated, so predictions for upcoming stops never enter the statistics.
- Buses are sampled at 15% (§7.6), so counts are sample counts, not network totals. They are comparable between hours and dates, not absolute.

### 9.3 Output contract

`aggregate_delays` returns a list of rows with: the dimension key (`route_id`, `stop_id`, integer `hour`, or ISO `date`; `"unknown"` for missing), `average_delay_seconds`, `median_delay_seconds`, `max_delay_seconds`, `sample_count`, `on_time_percent`, `delayed_percent`, `aggregation`, and `value_seconds` (the median when `aggregation=median`, else the average). Hour and date results are sorted ascending by the key; route and stop results are sorted by `value_seconds` descending.

Measured latency on the live data (median of 5 requests, default filters). On 2026-12-03 with 342,004 events: 0.004–0.29 s per endpoint. On 2026-12-04 with 378,728 events: `/analytics/overview` 0.09 s, `/analytics/delays?limit=1000` 0.04–0.06 s, `by-line` 0.011 s, `by-hour` 0.005–0.013 s, `by-date` 0.004–0.007 s (all from the rollup); `aggregation=median` 0.14–0.23 s and `by-stop` 0.43 s (these read `delay_events` and grow with the data). On 2026-12-05, after collection stopped, with 496,277 occurred events: `/analytics/overview` 0.10 s, `/analytics/delays?limit=1000` 0.05 s, `by-line` 0.013 s, `by-hour` and `by-date` 0.005 s; `aggregation=median` 0.17–0.29 s, `by-stop` 0.49 s and `by-stop` with the median 0.51 s.

---

## 10. API reference

Base path `/api/v1`. Interactive docs: `/docs`; schema: `/openapi.json`. All endpoints are `GET`.

| Endpoint | Description |
| --- | --- |
| `/health` | Liveness check. |
| `/vehicles?line=` | Latest position per vehicle seen in the last 10 minutes, with vehicle type and, when the trip is in the sample, the delay reported in the last 5 minutes. |
| `/routes`, `/stops` | Static schedule reference data (stops only with coordinates). |
| `/analytics/overview` | Network summary (§9). |
| `/analytics/delays` | Latest occurred delay events (`limit` 1–1000; filters `route_id`, `vehicle_type`, `stop_id`, `start_date`, `end_date`). |
| `/analytics/delays/by-line`, `/by-stop`, `/by-hour`, `/by-date` | Aggregates by route, stop, Budapest-local hour, or local date. |
| `/weather/current` | Current Budapest weather (503 if the provider is unavailable). |
| `/weather/history?start_date=&end_date=` | Historical hourly weather, at most 32 days. |
| `/predictions/model-status` | The evaluation report of the published model, plus `collected_observations`; otherwise an unavailable reason and `observations_required`. |
| `/predictions/delay?route_id=&stop_id=&stop_sequence=&at=` | Predicted delay in seconds (503 until a validated model exists; **422** for a route whose vehicle type is excluded, i.e. metro and ferry, §11.1). |
| `/system/data-status` | BKK configured flag, realtime freshness (2-minute window), weather provider, and the six latest ingestion runs. |

Analytics filters: `route_id`, `vehicle_type`, `stop_id`, `start_date`, `end_date`, `hour` (0–23), `weekday` (0–6, Monday = 0), `aggregation` (`average` or `median`). An end date before the start date returns HTTP 422. `by-stop` accepts `route_id`, `vehicle_type`, the date range, and `aggregation`.

Error responses never contain provider URLs or credentials.

---

## 11. Machine learning: delay prediction

### 11.1 Task and target

**Regression:** predict the delay in seconds that a given route and stop will show at a given time. The target is `delay_events.delay_seconds` of an occurred stop event. Positive means late.

**What the label is.** The stored delay is BKK's last reported stop time for that stop event minus its scheduled time from the static GTFS schedule (§7.5, §7.8): the feed contains no delay field. It is the best available signal in the official data, but it is a reported value, not an independently measured arrival time. A model trained on it learns to reproduce the patterns in BKK's own reporting.

**Excluded vehicle types.** The computed delay is exactly 0 for every metro event (lines 5100, 5200, 5300, 5400) and every ferry event (route 8140): all their stop-time updates have `schedule_relationship = NO_DATA`, so BKK publishes the timetable time (§7.4). On the data of 2026-12-04 (13:50 UTC) this was 37,065 metro and 136 ferry occurred events, each with a single distinct value. There is nothing to learn from them, and a model that learns "metro = 0" lowers the overall MAE without saying anything about real delays. Vehicle types `TRAIN_EXCLUDED_VEHICLE_TYPES` (default `1,4`) are therefore **not sampled for training, not evaluated, and not predicted**: the sampler skips them, `train_rows` drops them as a second guard, `predict` raises `UnsupportedVehicleType`, and `/predictions/delay` answers HTTP 422 for such a route. The events stay in the database and in the analytics views. Rows whose vehicle type is unknown (NULL) are kept.

### 11.2 Training data selection

Implemented in `app/services/training_data.py` and used by `scripts/train_model.py`.

1. **Usable events:** `occurred`, delay not null, delay within `[DELAY_MIN_SECONDS, DELAY_MAX_SECONDS]`, `local_date >= today − TRAIN_LOOKBACK_DAYS` (default: `EVENT_RETENTION_DAYS`, 30), and a vehicle type that is not in `TRAIN_EXCLUDED_VEHICLE_TYPES` (or is unknown). Excluded types take no part in the quota budget.
2. **Cells:** count usable events per `(local_date, vehicle_type, local_hour)`.
3. **Quotas by water-filling:** find the largest level `L ≤ TRAIN_CELL_CAP` (1,500) such that `Σ min(count_cell, L) ≤ TRAIN_MAX_ROWS` (150,000), by binary search. Every cell contributes `min(count, L)` rows. Small cells keep everything they have; large cells are cut to `L`. A quiet cell, such as suburban rail (HÉV) at 06:00, is therefore not crowded out by a busy one, such as buses at 17:00.
4. **Rows within a cell:** taken in a deterministic pseudo-random order (`md5(trip_id:stop_sequence)` on PostgreSQL) up to the cell's quota, so the same data gives the same sample.
5. **Streaming:** rows are read cell by cell and never loaded all at once.
6. **Time of a row:** `event_timestamp` (falling back to `last_observed_at`). All time features come from it.
7. **Weather join:** the row time is truncated to the hour (UTC) and matched with `weather_observations`. If no weather row exists for that hour, the row has no weather features.

Each sampled row carries `service_date` and `trip_id` (used by the cross-validation to keep a trip's stops together, §11.9). The sampler's summary also reports `excluded_vehicle_types` and `excluded_rows`. The script prints one line describing the sample (rows, cells, days, vehicle types, hours, and how many usable events exist) and then the result dictionary.

**Final data set (used by every result in §11.8–§11.11).** Collection stopped on 2026-12-05 at 11:30 local time with 496,277 occurred events. 56,147 of them are metro or ferry, which leaves 440,130 usable events in 276 cells: five days, four vehicle types (tram, bus, trolleybus, HÉV) and all 24 hours. The water-filling level is L = 689, and the sample has 149,909 rows (sample summary in `cv_grouped.json`). The share figures below were measured on the database and the cached sample; the feed column is the 93,700-row snapshot of §7.4.

| Share by vehicle type (%) | Bus | Tram | Trolleybus | Metro | HÉV |
| --- | --- | --- | --- | --- | --- |
| Feed snapshot (2026-12-05) | 71.0 | 16.8 | 6.8 | 3.3 | 0.8 |
| Stored occurred events (496,277) | 37.1 | 35.9 | 10.5 | 11.3 | 5.2 |
| Training sample (149,909) | 31.2 | 27.7 | 24.0 | excluded | 17.2 |

| Delay (share in %) | < −300 s | −300 to −60 s | ±60 s | 60 to 300 s | 300 to 900 s | > 900 s | Median | Mean | 90th percentile |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Usable events (440,130) | 0.5 | 2.1 | 42.3 | 44.7 | 8.8 | 1.6 | 72 s | 129 s | 309 s |
| Training sample (149,909) | 0.3 | 2.0 | 46.0 | 44.2 | 6.6 | 0.9 | 64 s | 108 s | 254 s |

- **Vehicle types are balanced** by the trip sampling (§7.6) and the cell quotas: buses fall from 71% of the feed rows to 31% of the training sample, while HÉV rises from 0.8% to 17.2%.
- **Time coverage is the weak point.** The usable events come from Friday 2026-11-13 (35.7%), Saturday 11-14 (1.1%, 4,866 events), Thursday 12-03 (22.6%), Friday 12-04 (31.5%) and Saturday 12-05 until 11:30 (9.1%, 40,149 events). Weekends are 10% of the data and the data set contains no Sunday. Every hour is covered, but 00–03 h holds only 2.4% of the usable events and 15–18 h holds 30%; in the sample these shares are 6.7% and 20.9%.
- **The target is right-skewed:** 55% of the usable events are more than 60 s late and 3% more than 60 s early. The training sample is less skewed, probably because the quotas cap the busy afternoon cells.

### 11.3 Features

Built by `make_features` for training and prediction alike. The local time is Budapest time.

| Feature | Encoding | Description |
| --- | --- | --- |
| `route_id` | one-hot (string) | The line. |
| `stop_id` | one-hot (string) | One of the **400 most frequent stops in the training part**; every other stop becomes the category `other`. |
| `stop_sequence` | numeric | Position of the stop in the trip (−1 if unknown). |
| `vehicle_type` | numeric (integer code) | GTFS route type (−1 if unknown). Passed as a number, so trees split on it directly. |
| `hour_sin`, `hour_cos` | numeric | Local hour as a point on a circle, so 23:00 and 00:00 are adjacent. |
| `weekday_sin`, `weekday_cos` | numeric | Day of week on a circle. |
| `weekend` | 0/1 | Saturday or Sunday. |
| `month` | numeric | Calendar month. |
| `peak_hour` | 0/1 | Local hour in 7, 8, 9, 16, 17, 18. |
| `weather_available` | 0/1 | Whether a weather record was joined. |
| `weather_temperature_c`, `weather_apparent_temperature_c`, `weather_precipitation_mm`, `weather_rain_mm`, `weather_snowfall_cm`, `weather_wind_speed_kmh`, `weather_wind_gusts_kmh`, `weather_humidity_pct`, `weather_cloud_cover_pct`, `weather_weather_code` | numeric | Hourly weather. Present only when joined and not null; an absent feature is zero in the sparse matrix, and `weather_available` tells the model which case applies. |

The set contains only information known *before* the stop time (line, stop, time, weather). It contains no information about the current state of the vehicle or the delay already built up on the trip (§11.9).

### 11.4 Training procedure (`train_rows` in `app/ml.py`, candidates in `app/ml_candidates.py`)
1. **Filter** rows to those with a delay and a time, and drop vehicle types in `TRAIN_EXCLUDED_VEHICLE_TYPES` (second guard, §11.1).
2. **Minimum gate:** fewer than `MINIMUM_ROWS` (500) rows → return `{available: False, reason, sample_count}` and train nothing.
3. **Sort by time and split chronologically into three windows**, with no shuffling:
   - **test** = the last 20% (reporting only; never used for tuning or early stopping),
   - **validation** = the last 20% of what remains (16% of all rows; used for early stopping, hyperparameter choice and the choice between model families),
   - **train** = the first 64%.
4. **Stop vocabulary:** the 400 most frequent stops come from the **training window only**.
5. **Encode:** `DictVectorizer(sparse=True, dtype=float32)` fitted on the training window and applied to the other two (sparse CSR, 32-bit indices).
6. **Three model families are trained on the same split:**
   - **ExtraTrees** (the former model): `n_estimators=80, min_samples_leaf=10, max_depth=18, max_features="sqrt"`. It minimises squared error.
   - **XGBoost** (`XGBRegressor`, `objective="reg:absoluteerror"`, `eval_metric="mae"`, `tree_method="hist"`, `subsample=0.8`, `colsample_bytree=0.8`, up to 1,500 rounds, early stopping after 50 rounds without a validation improvement). Grid of three configurations: `(max_depth, learning_rate, min_child_weight)` = (4, 0.05, 5), (6, 0.05, 10), (8, 0.03, 20).
   - **Deep neural network** (PyTorch MLP). Inputs are the one-hot and numeric features scaled by their standard deviation (`StandardScaler(with_mean=False)`, which keeps the matrix sparse). Layers are `Linear → ReLU → Dropout`, ending in one linear output. The target is divided by 100 s. Loss: Huber with δ = 100 s (L2 for small errors, L1 for the heavy tail, so the loss is close to the MAE that is reported). `AdamW`, batch size 512, `ReduceLROnPlateau(factor 0.5, patience 3)`, at most 60 epochs, early stopping with patience 10 on validation MAE, and the weights of the best epoch are restored. One size since 2026-12-05: (512, 256, 128), dropout 0.3, lr 5e-4, weight decay 1e-3 (the best of three sizes on the data of 2026-12-04; the other two, (128, 64) and (256, 128, 64), were dropped).
7. **Per-epoch logging of the DNN.** After every epoch the loss and the MAE (in seconds) are computed on the **whole training window and the whole validation window in evaluation mode** (dropout off), so the two curves are comparable. They are written to the console (`dnn-N epoch k/60 loss train=… val=… | MAE train=…s val=…s | lr=…`), to `training_history.json` (all configurations and the XGBoost rounds) and to `dnn_training_log.csv` (the best DNN configuration).
8. **Selection.** Inside each family the configuration with the lowest **validation** MAE is kept. The family with the lowest validation MAE is the published model. The test window is used only to report the result.
9. **Baselines, per line** (`line_baselines` in `app/ml.py`; fitted on the training window, scored on the test window): every test row is predicted with the mean (*line mean*, `baseline_mae_seconds`) or the median (*line median*, `median_baseline_mae_seconds`) of the delays of its own `route_id` in the training window, so only that line's observations enter. A line without training rows falls back to the overall training mean or median; the number of such rows is reported as `baseline_fallback_rows`. Until 2026-12-04 the baselines were global constants (the mean and median of all training rows).
10. **Metrics** on the test window for the published model: MAE, RMSE, R², both baseline MAEs, the row count, `model_beats_baseline` (MAE < mean-baseline MAE), `beats_median_baseline`, and breakdowns by route, vehicle type and Budapest-local hour (each with the model, mean-baseline and median-baseline MAE). `candidates` in `evaluation.json` lists every configuration with validation MAE, test MAE, RMSE, parameters and training time.
11. **Publish gate:** if the selected model does **not** beat the *mean* baseline on the test window, return `{available: False, reason: "Candidate did not outperform the per-line historical mean baseline", metrics, candidates}` and write **no model**; any previously published model stays. Otherwise write the artifacts.
### 11.5 Artifacts and status
Written to `MODEL_PATH` (`ml/artifacts` inside the API container, the `model-artifacts` volume):
- `delay_model.joblib`: the **winning** predictor, the encoder, `model_type`, the version string and the set of known stops. A DNN is stored as plain NumPy weights plus its scaler, so the API serves it without importing PyTorch.
- `evaluation.json`: `available`, `version`, `model_type`, `selected_configuration`, `excluded_vehicle_types`, `split` (row counts), `trained_at`, `sample_count`, `metrics` and `candidates`. `/predictions/model-status` passes it through, and the Predictions page uses `excluded_vehicle_types` to hide metro and ferry lines from the route selector.
- `training_history.json`: per-epoch (DNN) and per-round (XGBoost) train and validation curves of every configuration.
- `dnn_training_log.csv`: the best DNN configuration, one row per epoch (`epoch, train_loss, val_loss, train_mae_seconds, val_mae_seconds, lr`).
`/predictions/model-status` reports `available: true` only if both files exist and `metrics.model_beats_baseline` is true. Version string: `delay-v6-<type>` (`delay-v6-dnn`, `delay-v6-xgboost`, `delay-v6-extra-trees`); `v6` marks the per-line baselines and the single DNN size. `python -m scripts.train_model --families xgboost` (or any comma-separated subset of `extra_trees,xgboost,dnn`) restricts which families are trained and can win.
### 11.6 Prediction (`predict`)
For `/predictions/delay` the API:
1. Verifies a validated model exists (otherwise HTTP 503 with the reason).
2. Fetches the Open-Meteo forecast and picks the hourly weather nearest to the requested time (only if within 1 hour; otherwise no weather features).
3. Looks up the route's vehicle type. For an excluded type (metro, ferry) it stops here with HTTP 422 and does not call the weather service.
4. Builds the same feature vector as in training (stops not among the known 400 become `other`), encodes it with the stored encoder and returns the predicted delay in seconds with the model version, `model_type`, issue time and the weather used. Whichever family won serves the endpoint.
The model file is cached in memory and reloaded only when its modification time changes. Measured on 2026-12-04 with the DNN: the first call took about 0.2 s (file load and the weather request), later calls 5–6 ms. On 2026-12-05 with XGBoost: the first call after a restart took 2.5 s (loading the model, importing XGBoost and the weather request), later calls 7–8 ms.
### 11.7 Readiness: how much data before training

`python -m scripts.data_readiness` evaluates the occurred events against configurable thresholds (`READY_*`, §12). Events of excluded vehicle types (metro, ferry) are not counted, because they are not used for training and prints `READY` or `NOT READY` with the reasons:

| Check | Default |
| --- | --- |
| Covered days (a day counts with at least 5,000 events) | at least 14 |
| Weekday days / weekend days among them | at least 8 / at least 4 |
| Total occurred events | at least 200,000 |
| Vehicle types 0, 3, 11 (`READY_REQUIRED_VEHICLE_TYPES`) | at least 5,000 events each |
| Local hours 4–23 | at least 3,000 events each |

It also prints events per vehicle type and per hour, the measured events per covered day, the under-covered types and hours, and "about N more calendar days". The estimate converts missing weekdays and weekend days to calendar days (×1.4 and ×3.5) and missing event counts using the measured per-day rate. It reports "cannot estimate" when a required type or hour has a rate of zero, for example when the host was never running at 04:00–06:00.

**Practical answer to "how long should I collect?"** The defaults require at least 14 covered days including two full weekends, so plan on **two to three weeks of continuous collection, and three to four weeks for better weekday/weekend and weather variety**. The 4–6 o'clock hours only fill if the machine stays awake overnight. Run the readiness command periodically; train when it says `READY`.

### 11.8 Results of the production training (chronological split)
Run of 2026-12-05 11:03 UTC on the final data set (collection stopped on 2026-12-05 at 10:30 UTC). Sample: 149,909 rows from 276 cells over 5 calendar days (440,130 usable events; metro and ferry excluded, 56,147 rows). Split: 95,941 train, 23,986 validation, 29,982 test rows. Baselines are per line (§11.4). All MAE values are in seconds.

| Model | Validation MAE | Test MAE | Test RMSE | Training time |
| --- | --- | --- | --- | --- |
| Line mean (baseline) | n/a | 94.2 | n/a | n/a |
| Line median (baseline) | n/a | 83.7 | n/a | n/a |
| `extra_trees` (80 trees, depth 18, min. leaf 10) | 108.1 | 88.3 | 180.1 | 3.6 s |
| `xgboost-1` (depth 4, lr 0.05, min. child weight 5) | 101.1 | 79.4 | 178.5 | 7.5 s |
| `xgboost-2` (depth 6, lr 0.05, min. child weight 10) | 101.1 | 79.2 | 178.3 | 6.1 s |
| `xgboost-3` (depth 8, lr 0.03, min. child weight 20) | 101.1 | 78.6 | 177.9 | 10.2 s |
| `dnn-1` (512-256-128, dropout 0.3, lr 5e-4, wd 1e-3) | 97.8 | 79.9 | 177.9 | 69.9 s |

With all three families the selection rule (lowest validation MAE) picked the DNN (`delay-v6-dnn`): validation 97.8 s against 101.1 s for the best XGBoost, but its test MAE (79.9 s) is higher than XGBoost's (78.6 s). The trip-grouped cross-validation (§11.9) also ranks XGBoost first, in all four folds. The all-family run is kept as `evaluation_all_families_20261205.json` in `MODEL_PATH`. The published model was therefore trained with `python -m scripts.train_model --families xgboost`; this rerun reproduced the XGBoost numbers above exactly. **Served model: `delay-v6-xgboost`** (`xgboost-3`, depth 8, learning rate 0.03, best iteration 165), trained 2026-12-05 12:18 UTC: test MAE 78.6 s against 83.7 s (line median) and 94.2 s (line mean), RMSE 177.9 s, R² 0.040; 242 test rows belonged to lines without training rows and used the overall training mean and median.

By vehicle type (test window, served XGBoost / line mean / line median MAE):

| Type | Rows | XGBoost | Line mean | Line median |
| --- | --- | --- | --- | --- |
| HÉV (109) | 4,422 | 43.1 | 49.6 | 45.6 |
| Tram (0) | 8,515 | 83.6 | 100.1 | 89.4 |
| Trolleybus (11) | 6,792 | 93.0 | 110.2 | 99.4 |
| Bus (3) | 10,253 | 80.1 | 97.8 | 84.9 |

The test window (2026-12-04 20:00 to 2026-12-05 11:30 local time, mostly a Saturday) differs from the training window (§11.10); its delays vary less, so its MAE is lower than in the cross-validation and the two are not comparable. The earlier results of this section (4-day data, global baselines, three DNN sizes; for example DNN test MAE 78.1 s on 2026-12-04) are superseded.

### 11.9 Cross-validated comparison against per-line baselines
Code: `app/cross_validation.py`, `scripts/cross_validate.py`. Results: `cv_grouped.json` and `cv_plain.json` in `MODEL_PATH`, and the DNN learning curves in `cv_grouped_dnn_curves.csv` and `cv_plain_dnn_curves.csv`. Nothing here changes the published model.

**Protocol**
- **Data:** the same stratified sample of 149,909 rows as in §11.8, drawn once (2026-12-05 11:03 UTC) and cached so both protocols use identical rows.
- **4-fold cross-validation, one run:** each fold trains on 75% of the rows (on average 112,432) and validates on the other 25% (about 37,477). `plain` assigns rows at random; `grouped` keeps all rows of one trip (same service date and trip id) on the same side (`GroupKFold(4, shuffle=True, random_state=42)`).
- **Fitted on the training part only:** the stop vocabulary (top 400), the one-hot encoder, the feature scaler, the model weights and the baselines.
- **Models (one configuration each):** ExtraTrees (80 trees, depth 18, min. leaf 10); XGBoost (absolute-error objective, depth 8, learning rate 0.03, min. child weight 20, at most 1,500 rounds, early stopping after 50 rounds); DNN 512-256-128 (dropout 0.3, Huber δ = 100 s, AdamW lr 5e-4, weight decay 1e-3, batch 512, at most 60 epochs, patience 10, best epoch restored).
- **Early stopping on the validation fold.** XGBoost and the DNN stop on the MAE of the 25% validation fold, so that fold also chooses their stopping point; their figures are therefore slightly optimistic. ExtraTrees and the baselines involve no such choice.
- **Baselines:** every validation row is predicted with the training mean (*line mean*) or median (*line median*) of its own `route_id`. A line without training rows falls back to the overall training mean or median: 14, 14, 209, 360 rows in the four grouped folds (597 of 149,909, 0.4%), 0, 0, 0, 1 in the plain folds.
- **Statistics:** mean ± standard deviation over the 4 folds; the paired per-fold gain over a baseline with a Nadeau–Bengio corrected 95% interval (the folds share training data).

**Results** (MAE in seconds on the validation folds, mean ± standard deviation over 4 folds)

| Protocol | Line mean | Line median | ExtraTrees | XGBoost | DNN |
| --- | --- | --- | --- | --- | --- |
| **Grouped by trip** (figure to quote) | 104.5 ± 3.3 | 96.9 ± 3.6 | 100.4 ± 2.9 | 86.9 ± 3.0 | 87.7 ± 3.0 |
| Plain (rows at random) | 103.1 ± 0.4 | 95.8 ± 0.5 | 99.7 ± 0.1 | 84.1 ± 0.4 | 81.1 ± 0.2 |

| Protocol | R² Line mean | R² Line median | R² ExtraTrees | R² XGBoost | R² DNN |
| --- | --- | --- | --- | --- | --- |
| Grouped | 0.034 | -0.008 | 0.091 | 0.148 | 0.151 |
| Plain | 0.053 | -0.002 | 0.115 | 0.165 | 0.218 |

Per fold (grouped):

| Fold | Validation rows | Line mean | Line median | ExtraTrees | XGBoost | DNN | XGBoost rounds | DNN best / last epoch |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 37,869 | 108.2 | 100.5 | 102.9 | 88.9 | 89.8 | 1500 | 17 / 27 |
| 2 | 37,314 | 105.4 | 98.1 | 101.8 | 88.0 | 88.7 | 1500 | 24 / 34 |
| 3 | 37,440 | 104.2 | 96.7 | 100.6 | 88.1 | 88.9 | 1500 | 18 / 28 |
| 4 | 37,286 | 100.2 | 92.1 | 96.3 | 82.5 | 83.2 | 1500 | 18 / 28 |

Gain over the line median (seconds, 95% interval, folds better):

| Model | Grouped | Plain |
| --- | --- | --- |
| ExtraTrees | -3.5 (-5.6 to -1.5), 0/4 | -3.9 (-4.9 to -3.0), 0/4 |
| XGBoost | 10.0 (7.0 to 13.0), 4/4 | 11.6 (10.6 to 12.7), 4/4 |
| DNN | 9.2 (6.2 to 12.2), 4/4 | 14.6 (13.9 to 15.4), 4/4 |

- **Which number to quote:** the grouped result. XGBoost (86.9 s) and the DNN (87.7 s) beat the line median (96.9 s) in all four folds, by about 10%. XGBoost is better than the DNN in every grouped fold, by 0.7–0.9 s.
- **ExtraTrees** (squared-error criterion) is worse than the line median in every fold under both protocols. The line mean is weaker than the line median because the target is right-skewed.
- **Plain is optimistic.** The other stops of a validated trip are in the training part. The DNN's validation MAE kept falling until the 60-epoch cap (best epoch 60, 59, 59, 60 of 60, against 17, 24, 18, 18 when trips are grouped), and the DNN ends 2.8–3.2 s ahead of XGBoost. The small standard deviations of the plain run come from the same effect and are not a sign of precision.
- **XGBoost hit its 1,500-round cap in every fold** while still improving: by 0.17–0.24 s over the last 250 rounds in the grouped folds and 0.9–1.0 s over the last 500 rounds in the plain folds. A higher cap would lower its MAE slightly.
- **Not forward-looking.** Even the grouped folds contain other trips of the same day in training; with five days a leave-one-day-out test was not run, so the error on a new day will be higher.
- **Learning curves** (grouped, fold 1): training MAE 90.4 → 75.3 s over 27 epochs while the validation MAE flattens at 89.8–90.3 s after epoch 11; the best epoch (17) is restored. The other grouped folds stop at epochs 34, 28 and 28. In the plain folds the validation MAE decreases monotonically to about 81 s.
- **Cost:** per grouped fold ExtraTrees took about 5 s, XGBoost 109–244 s and the DNN 157–240 s (both protocols ran at the same time on 8 CPU cores).

### 11.10 Composition of the training and test sets
Shares in percent of the rows of each set. The cross-validation folds are representative: in every fold the training part and the validation fold match the sample to within 2.8 percentage points for vehicle type and 1.0 for hour (grouped), 1.0 and 0.4 (plain). The chronological windows of §11.8 are not:

| Set | Period (local time) | Rows | Tram | Bus | Trolleybus | HÉV | 00–03 h | 04–07 h | 08–11 h | 12–15 h | 16–19 h | 20–23 h |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Sample (= every CV fold) | 2026-11-13 – 2026-12-05 11:30 | 149,909 | 27.7 | 31.2 | 24.0 | 17.2 | 6.7 | 12.2 | 21.5 | 20.4 | 20.7 | 18.5 |
| Chronological train (64%) | 2026-11-13 07:27 – 2026-12-04 10:23 | 95,941 | 27.5 | 31.1 | 23.8 | 17.7 | 7.7 | 10.1 | 19.3 | 21.1 | 22.4 | 19.4 |
| Chronological validation (16%) | 2026-12-04 10:23 – 2026-12-04 20:00 | 23,986 | 27.6 | 27.6 | 26.6 | 18.2 | 0.0 | 0.0 | 16.9 | 43.2 | 39.8 | 0.1 |
| Chronological test (20%) | 2026-12-04 20:00 – 2026-12-05 11:30 | 29,982 | 28.4 | 34.2 | 22.7 | 14.7 | 8.8 | 28.6 | 32.1 | 0.0 | 0.0 | 30.5 |

The chronological validation window is a single daytime (Friday 2026-12-04, 10:23–20:00, no rows at 00–07 h), and the test window is Friday evening plus Saturday until 11:30 (no rows at 12–19 h). This is why validation and test MAE differ so much in §11.8 and why the cross-validation is the reference.

### 11.11 Error of single predictions and how to read the MAE
The MAE is the average absolute difference between the predicted and the true delay of one stop event (one row: one trip, one day, one stop). The delays are right-skewed (sample median 64 s, mean 108 s, standard deviation 214 s), and a few large misses raise the average. The figures below pool the 149,909 out-of-fold predictions of the grouped run (each row predicted once, by a model that had not seen its trip).

| Absolute error of one prediction | Line mean | Line median | ExtraTrees | XGBoost | DNN |
| --- | --- | --- | --- | --- | --- |
| Mean (= MAE) | 104.5 s | 96.9 s | 100.4 s | 86.9 s | 87.7 s |
| Median | 66.7 s | 54.0 s | 67.0 s | 47.9 s | 47.7 s |
| 75th percentile | 119.0 s | 100.0 s | 111.8 s | 95.6 s | 97.0 s |
| 90th percentile | 198.9 s | 194.0 s | 176.2 s | 174.6 s | 181.0 s |
| 95th percentile | 300.5 s | 314.0 s | 279.6 s | 269.6 s | 275.4 s |
| 99th percentile | 741.0 s | 791.0 s | 716.7 s | 664.1 s | 659.5 s |
| Within ±30 s | 23.9% | 31.0% | 22.3% | 34.6% | 34.7% |
| Within ±60 s | 45.9% | 54.2% | 45.2% | 58.2% | 58.2% |
| Within ±120 s | 75.3% | 80.6% | 78.9% | 82.0% | 81.2% |
| Mean signed error | +0.2 s | -37.5 s | -0.3 s | -23.2 s | -24.4 s |

XGBoost and the DNN predict on average 23–24 s too low: their losses are close to an absolute error, which targets the median of a right-skewed target.

**By vehicle type** (grouped, MAE in seconds):

| Type | Rows | Line mean | Line median | ExtraTrees | XGBoost | DNN | DNN median error |
| --- | --- | --- | --- | --- | --- | --- | --- |
| HÉV (109) | 25,727 | 47.9 | 44.7 | 52.5 | 40.0 | 39.3 | 21.6 |
| Tram (0) | 41,485 | 122.5 | 111.6 | 112.8 | 96.2 | 96.6 | 52.8 |
| Trolleybus (11) | 35,992 | 117.6 | 111.4 | 110.9 | 98.1 | 99.3 | 59.2 |
| Bus (3) | 46,705 | 109.7 | 101.4 | 107.7 | 95.8 | 97.4 | 58.6 |

**By local hour** (grouped, MAE in seconds):

| Hour | Rows | Line median | XGBoost | DNN |
| --- | --- | --- | --- | --- |
| 0 | 3,784 | 106.5 | 100.1 | 102.4 |
| 1 | 1,916 | 80.1 | 78.4 | 77.9 |
| 2 | 2,312 | 86.8 | 82.0 | 83.5 |
| 3 | 2,047 | 76.8 | 74.4 | 75.9 |
| 4 | 3,318 | 60.3 | 54.1 | 53.7 |
| 5 | 4,617 | 71.0 | 66.3 | 66.1 |
| 6 | 5,044 | 71.4 | 66.7 | 67.3 |
| 7 | 5,257 | 83.0 | 77.7 | 77.6 |
| 8 | 5,418 | 83.3 | 76.7 | 77.2 |
| 9 | 7,228 | 78.7 | 74.5 | 73.6 |
| 10 | 9,907 | 82.9 | 76.3 | 75.7 |
| 11 | 9,671 | 93.4 | 85.7 | 85.1 |
| 12 | 7,544 | 98.3 | 90.7 | 89.6 |
| 13 | 7,533 | 97.8 | 88.6 | 88.7 |
| 14 | 7,489 | 106.3 | 92.0 | 92.9 |
| 15 | 8,060 | 119.8 | 101.0 | 103.3 |
| 16 | 7,942 | 133.3 | 108.4 | 112.4 |
| 17 | 7,398 | 137.8 | 111.1 | 113.6 |
| 18 | 7,987 | 118.5 | 100.7 | 100.1 |
| 19 | 7,679 | 116.5 | 106.3 | 110.0 |
| 20 | 7,447 | 94.4 | 89.6 | 90.9 |
| 21 | 7,268 | 83.1 | 78.4 | 79.0 |
| 22 | 6,942 | 77.8 | 70.9 | 71.5 |
| 23 | 6,101 | 87.6 | 81.4 | 82.6 |

The error follows the delay level: about 54 s at 04 h and 108–114 s at 16–17 h, where the models gain 21–27 s over the line median. At night (00–03 h) the gain is 1–6 s.

**In short:** both XGBoost and the DNN are about 10% better than predicting each line's median delay, the same direction in all four folds, but R² is about 0.15 and half of the predictions are still off by 48 s or more.

### 11.12 Limitations of the model and ideas

- **No state features.** The most informative predictor of a stop's delay is probably the delay already measured earlier on the same trip (at the previous stop) or on the vehicle. The features contain none of that. Adding such lag features is the main modelling improvement not yet implemented; its benefit has not been measured.
- **Label is BKK's report** (§11.1).
- **Publish gate is the per-line mean baseline.** The per-line median baseline is reported (`beats_median_baseline`) but does not gate publishing. The served XGBoost also passes the stricter test (78.6 s against 83.7 s on the test window).
- **Metro and ferry carry no delay information** (constant 0 in the BKK feed, §11.1), so no model is offered for them. If BKK starts reporting real metro delays, remove `1` from `TRAIN_EXCLUDED_VEHICLE_TYPES`; the exclusion is based on observation, not on a rule of the feed.
- **Window effects.** Five calendar days of data; the chronological train, validation and test windows are different parts of those days (§11.10), so a single split is sensitive to which hours fall where. Use the cross-validated figure (§11.9).
- **The cross-validation is not forward-looking.** Even the trip-grouped folds contain other trips of the same day in the training part. A leave-one-day-out evaluation needs more days than the five collected.
- **Large delays are unpredictable with these features** (§11.11): the 99th percentile of the absolute error is about 660 s for XGBoost and the DNN.
- **Outliers** beyond −1800 / +7200 s are removed from training, which also removes rare severe disruptions from what the model can predict.
- **Prediction horizon.** Weather comes from a one-day forecast, so predictions for times more than about a day ahead have no weather features.
- **Category coverage.** Stops outside the top 400 share one category; lines unseen in training get no learned effect.

### 11.13 Retraining

```bash
docker compose exec api python -m scripts.train_model                      # all three families
docker compose exec api python -m scripts.train_model --families xgboost   # what is served now
```

Run it after `data_readiness` reports `READY`, and periodically afterwards. A failed candidate never replaces a published model. Back up a good model:

```bash
docker compose cp api:/app/ml/artifacts ./ml/artifacts
```

---

## 12. Configuration reference

Read from the environment and the project-root `.env` (`backend/app/core/config.py`; template in `.env.example`).

### 12.1 General and providers

| Key | Default | Meaning |
| --- | --- | --- |
| `APP_ENV`, `APP_DEBUG` | `development`, `false` | Runtime flags |
| `DATABASE_URL` | `sqlite:///./transit.db` (Compose overrides it with the `db` service) | SQLAlchemy URL. A plain `postgresql://` or `postgres://` URL (as Render issues it) is rewritten to `postgresql+psycopg://` |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated browser origins allowed to call the API (`GET` only) |
| `BKK_API_KEY` | empty | BKK key (server-side only; never in `VITE_*`) |
| `BKK_BASE_URL` | `https://go.bkk.hu/api/query/v1/ws/gtfs-rt/full` | Realtime base URL |
| `BKK_POLL_INTERVAL_SECONDS` | 15 (minimum 5) | Sleep between collection cycles |
| `COLLECT_FEEDS` | `VehiclePositions.pb,TripUpdates.pb` | Feeds the collector downloads each cycle. `VehiclePositions.pb` alone is a positions-only collector: it needs no static schedule and computes no delays. An unknown name stops the start-up with an error |
| `OPEN_METEO_BASE_URL`, `OPEN_METEO_ARCHIVE_URL` | Open-Meteo forecast / archive | Weather URLs |
| `BUDAPEST_LATITUDE`, `BUDAPEST_LONGITUDE` | 47.4979, 19.0402 | Weather location |
| `TIMEZONE` | `Europe/Budapest` | Passed to Open-Meteo |
| `WEATHER_CACHE_TTL_SECONDS` | 3600 | In-memory cache of the current forecast |
| `GTFS_URL` | empty | Optional default schedule URL |
| `LOG_LEVEL` | `INFO` | Collector log level |
| `MODEL_PATH` | `ml/artifacts` | Model artifact directory |

### 12.2 Delay rules and storage

| Key | Default | Meaning |
| --- | --- | --- |
| `DELAY_THRESHOLD_SECONDS` | 60 | On-time band half-width |
| `DELAY_MIN_SECONDS`, `DELAY_MAX_SECONDS` | −1800, 7200 | Accepted delay range; outside values are dropped |
| `EVENT_RETENTION_DAYS` | 30 | `delay_events` partition retention |
| `ROLLUP_RETENTION_DAYS` | 365 | Rollup retention |
| `VEHICLE_POSITION_RETENTION_HOURS` | 2 | Live position retention |
| `RETENTION_DAYS` | 90 | **Weather** retention only |
| `PARTITION_AHEAD_DAYS` | 3 | Future daily partitions created |
| `OCCURRED_GRACE_SECONDS` | 300 | Delay before a past event counts as occurred |
| `HOUSEKEEPING_INTERVAL_SECONDS` | 600 | Housekeeping period |
| `UPSERT_CHUNK_SIZE` | 2000 | Rows per upsert and commit |

### 12.3 Sampling and quotas

| Key | Default | Meaning |
| --- | --- | --- |
| `SAMPLING_RATES` | `1:1.0,0:1.0,2:1.0,109:1.0,4:1.0,11:0.5,3:0.15` | `route_type:keep_rate` pairs |
| `SAMPLING_DEFAULT_RATE` | 0.1 | Rate for unlisted or unknown types |
| `SAMPLING_CELL_DAILY_CAP` | 8000 | Max new stop events per (local date, vehicle type, local hour) |

### 12.4 Training and readiness

| Key | Default | Meaning |
| --- | --- | --- |
| `TRAIN_MAX_ROWS` | 150000 | Total rows in the training sample |
| `TRAIN_CELL_CAP` | 1500 | Maximum rows per cell |
| `TRAIN_LOOKBACK_DAYS` | unset (= `EVENT_RETENTION_DAYS`) | Age limit of training events |
| `TRAIN_EXCLUDED_VEHICLE_TYPES` | `1,4` | Vehicle types never trained on, evaluated on or predicted (metro and ferry report a constant 0 delay); also not counted by `data_readiness` |
| `READY_MIN_EVENTS_PER_DAY` | 5000 | Events for a day to count as covered |
| `READY_MIN_DAYS`, `READY_MIN_WEEKDAY_DAYS`, `READY_MIN_WEEKEND_DAYS` | 14, 8, 4 | Covered-day thresholds |
| `READY_MIN_EVENTS` | 200000 | Total occurred events |
| `READY_REQUIRED_VEHICLE_TYPES`, `READY_MIN_EVENTS_PER_TYPE` | `0,3,11`, 5000 | Per-type coverage |
| `READY_REQUIRED_HOURS`, `READY_MIN_EVENTS_PER_HOUR` | `4-23`, 3000 | Per-hour coverage |

---

## 13. Testing and quality

```bash
cd backend && python -m pytest && ruff check app tests scripts
cd frontend && npm run typecheck && npm run lint && npm run format:check && npm test && npm run build
```

Results recorded on 2026-12-06 for the working tree:

- **Backend tests:** `144 passed`, run inside the `api` image, which has XGBoost and PyTorch installed:
  ```bash
  docker compose run --rm --no-deps -T -w /src -v "$PWD/backend:/src" \
    -e DATABASE_URL=sqlite:////tmp/t.db api python -m pytest -q -p no:cacheprovider
  ```
  In a local virtual environment without PyTorch, 16 model tests fail with `ModuleNotFoundError` on import. `tests/test_api.py` starts the app lifespan, which connects to the `DATABASE_URL` of the project-root `.env`; pass `DATABASE_URL=sqlite:////tmp/t.db` so the suite never touches a real database.
- **Ruff:** `ruff check app tests scripts` (Ruff 0.17.4) reports 12 `E501` findings (line longer than 100 characters) in the model-comparison and cross-validation files (`app/cross_validation.py`, `app/ml.py`, `app/ml_candidates.py`, `app/services/training_data.py`, `scripts/cross_validate.py`, `scripts/train_model.py` and three test files). It was clean on 2026-12-03.
- **Frontend:** `typecheck`, `lint`, `format:check` and `build` pass; `npm test` runs 1 Vitest test, which passes.

Backend tests (fixtures and in-memory SQLite, no credentials) cover: GTFS parsing and the batched import; delay calculation and classification; feed normalization; event construction, upsert idempotency, out-of-order protection, partitions, retention, occurred sweep, and rollup; deterministic per-trip sampling and quota behaviour; the collector cycle; API contracts and analytics aggregation (average and median, thresholds, filters, local-time buckets); migrations; the legacy converter; the stratified training sampler, including the exclusion of metro and ferry (and that unknown vehicle types are kept); the readiness evaluation; the cross-validated comparison (every row validated once, trips never split in grouped mode, all three models and both per-line baselines scored, per-line baselines fitted on the training fold only with fallback for unseen lines, XGBoost and the DNN stopped on the validation fold, per-epoch DNN curves, the corrected confidence interval); the ML pipeline (minimum-rows gate, three-window chronological split, comparison of ExtraTrees, XGBoost and the DNN with selection by validation MAE, per-epoch DNN logs, NumPy forward pass against a manual computation, publish gate in both directions, prediction round trip); and the HTTP 422 for excluded vehicle types.

**Test coverage gap.** The tests run on SQLite. PostgreSQL-only paths (partition DDL, `ON CONFLICT` on a partitioned table, `percentile_cont`, `md5` ordering) are not covered by automated tests; they were verified by running against the live PostgreSQL database. The live run found one defect that SQLite could not reveal (a `GROUP BY` that PostgreSQL rejected), which has been fixed.

GitHub Actions runs Ruff and pytest (Python 3.12), and the frontend typecheck, lint, format check, tests, and build (Node 22) on every push and pull request. Not verified on CI: with the current working tree the Ruff step would fail on the `E501` findings above, and `ci.yml` installs `requirements.lock` without the PyTorch CPU index that the Dockerfile adds (`--extra-index-url https://download.pytorch.org/whl/cpu`), which the pinned `torch==2.15.0+cpu` most likely needs.

---

## 14. Operations runbook

### 14.1 Daily checks

```bash
docker compose ps
curl -s http://localhost:8000/api/v1/health
curl -s http://localhost:8000/api/v1/system/data-status
docker compose exec api python -m scripts.data_readiness
df -h /                                   # host free space
```

### 14.2 Looking at the data

Interactive SQL shell:

```bash
docker compose exec db psql -U postgres -d budapest_transit
```

Useful queries:

```sql
-- event counts and coverage
select local_date, count(*) events, count(*) filter (where occurred) occurred
from delay_events group by 1 order by 1;

-- events per vehicle type and hour for one day
select vehicle_type, local_hour, count(*) from delay_events
where local_date = current_date group by 1, 2 order by 1, 2;

-- latest collector runs
select source, status, records_count, started_at, finished_at
from ingestion_runs order by started_at desc limit 10;

-- table sizes
select relname, pg_size_pretty(pg_total_relation_size(oid))
from pg_class where relkind = 'r' and relnamespace = 'public'::regnamespace
order by pg_total_relation_size(oid) desc;
```

A GUI client (DBeaver, TablePlus) can connect to `localhost:5432`, database `budapest_transit`, user `postgres`, password `postgres` (development defaults). The API also exposes `/analytics/delays?limit=50` and the interactive `/docs`.

### 14.3 Backup and restore

```bash
# Database dump (compressed)
docker compose exec -T db pg_dump -U postgres budapest_transit | gzip > budapest_transit_$(date +%F).sql.gz

# Model artifacts
docker compose cp api:/app/ml/artifacts ./ml/artifacts
```

### 14.4 Routine tasks

| Task | Command |
| --- | --- |
| Pause / resume collection | `docker compose stop collector` / `docker compose start collector` |
| Refresh the schedule | `docker compose exec api python -m scripts.import_gtfs "<url>"` |
| Import weather | `docker compose exec api python -m scripts.import_weather <start> <end>` |
| Retrain | `docker compose exec api python -m scripts.train_model` |
| Cross-validate ExtraTrees, XGBoost and the DNN against per-line baselines (about 20–35 min per protocol on a laptop) | `docker compose exec api python -m scripts.cross_validate --protocol grouped` (also `plain`; `--refresh-sample` redraws the cached sample); results in `cv_<protocol>.json` and `cv_<protocol>_dnn_curves.csv` next to the model |
| Migrate legacy rows | `docker compose exec api python -m scripts.migrate_legacy_delays --dry-run` |
| Apply schema migrations | automatic when the `api` container starts (`alembic upgrade head`) |

### 14.5 Security notes

- The BKK key lives only in `.env` and the backend environment. It is passed to BKK as a query parameter, so the `httpx` logger is silenced and only exception types are stored.
- The database credentials in `docker-compose.yml` are development defaults and the database port is published to the host. Do not expose these ports beyond localhost.
- CORS allows `GET` from the origins listed in `CORS_ORIGINS` only (local frontend by default; add the deployed frontend domain explicitly, never `*`).

---

## 15. Known limitations

1. **Prediction quality is modest.** In the trip-grouped 4-fold cross-validation XGBoost reaches an MAE of 86.9 ± 3.0 s and the DNN 87.7 ± 3.0 s, against 96.9 ± 3.6 s for the per-line median baseline (about 10% better, in all four folds) and 104.5 ± 3.3 s for the per-line mean (§11.9). R² is about 0.15. Half of the predictions are off by 48 s or more, one in ten by more than 175 s (§11.11). On buses the gain over the line median is 4–6 s. More history is needed (§11.7), and likely better features (§11.12).
2. **The data covers few days.** Collection ran on 5 calendar days (Friday 2026-11-13, Saturday 2026-11-14, Thursday 2026-12-03, Friday 2026-12-04 and Saturday 2026-12-05 until 11:30) because the stack was not running in between; it was stopped on 2026-12-05 at 11:30. The two Saturdays hold 10% of the usable events (4,866 and 40,149), and the training data contains no Sunday. The collector was started again on Sunday 2026-12-06 at 14:52; that data is not yet part of any training run. Nights are thin (00–03 h: 2.4% of the usable events). Models trained on this cannot learn full weekday/weekend patterns.
3. **Weather is currently empty.** `weather_observations` held no rows when checked on 2026-12-03 and again on 2026-12-06. The weather imported earlier covered early 2026, older than `RETENTION_DAYS` (90), so it was most likely removed by the daily cleanup (which runs when the collector starts), and no import has covered the collection window (from 2026-11-13). The models trained so far therefore most likely had no weather features. Import recent weather (§5.2, step 3) before the next training. There is no scheduled weather import.
4. **Weather import and daylight-saving transitions.** Importing a window that contains a transition (for example 2026-03-29) failed once with a duplicate-key error on `(location_key, observed_at)`. The most likely cause is that Open-Meteo returns local clock times and the converted nonexistent or ambiguous hour collides with a neighbouring hour. This is not yet fixed; import windows that avoid the transition days.
5. **Sampling reduces absolute counts.** Buses are sampled at 15% and trolleybuses at 50%; statistics are comparable but they are not network totals. Some vehicles on the live map show no delay for the same reason.
6. **The label is derived from BKK's reported stop time and the GTFS schedule** (the feed has no delay field), not a ground-truth arrival time, and the rollup median shown for `aggregation=average` is an approximation (§9.2).
7. **Event data covers 30 days;** only the hourly rollup (365 days) reaches further back, and it has no stop dimension.
8. **No realtime backfill.** BKK's realtime feeds are not an archive.
9. **Schedule is replaced in place.** Historical schedule versions are not kept. The BKK feed supplies service days through `calendar_dates.txt` only.
10. **BKK Alerts are not persisted;** coordinates are plain latitude/longitude columns (no PostGIS).
11. **Frontend is a development server;** there is no production build or deployment configuration.
12. **Prediction endpoint fetches a weather forecast per request** (the model file itself is cached and reloaded only when it changes). With the served XGBoost model the first call after a restart took 2.5 s (loading the model, importing XGBoost and the weather request) and later calls 7–8 ms (measured on 2026-12-05; with the DNN on 2026-12-04: about 0.2 s and 5–6 ms).
13. **PostgreSQL-specific code is tested only against the live database,** not in automated tests (§13).
14. **Legacy table retained** (6 GB) until it is dropped manually (§8.6).
15. **Metro, ferry and rail.** The BKK VehiclePositions feed contains no metro vehicles, so the map cannot show them. Metro and ferry appear only in the delay statistics through TripUpdates, where the computed delay is always 0 (the reported stop time equals the schedule). They are still collected and shown in the analytics views, where their zeros lower averages, but they are excluded from model training, evaluation and prediction (§11.1). HÉV (type 109) is shown on the map. GTFS rail type 2 (MÁV) is not part of the imported BKK schedule, so no such vehicles or delays exist in the data. Roughly 9–12% of the vehicles on the map have a `route_id` that is not in the imported schedule and show no vehicle type.
