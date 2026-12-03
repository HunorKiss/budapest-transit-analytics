# Architecture

The app is a single API service, a React client, and PostgreSQL. The API owns credentials and calls BKK/Open-Meteo; the browser receives normalized application data.

```mermaid
flowchart LR
  BKK[BKK GTFS and GTFS-Realtime] --> I[Collector and GTFS importer]
  OM[Open-Meteo] --> W[Weather client]
  I --> DB[(PostgreSQL)]
  W --> DB
  DB --> S[Analytics and prediction services]
  S --> API[FastAPI /api/v1]
  API --> UI[React + TanStack Query]
  UI --> MAP[Leaflet]
  UI --> CHARTS[Recharts]
```

The collector is currently a configurable polling process (`python -m app.ingestion`); start it as a separate process from the API. It fetches vehicle and trip update feeds with a 15-second default interval (minimum 5 seconds) and records safe ingestion status. Trip updates are sampled and upserted as one row per stop event; housekeeping creates and drops daily partitions, refreshes the hourly rollup and prunes old vehicle positions. Alert feed fetching is not yet persisted. The static importer replaces core GTFS tables transactionally. The web client polls the normalized REST API.

## Module responsibilities

- `backend/app/api.py`: HTTP contracts and request validation.
- `backend/app/services/bkk.py`: BKK feed client and protobuf normalization.
- `backend/app/services/gtfs.py`: ZIP validation and idempotent static schedule import.
- `backend/app/services/weather.py`: Open-Meteo request and hourly normalization.
- `backend/app/services/delay.py`: nullable delay calculation and thresholds.
- `backend/app/services/analytics.py`: SQL aggregates over `delay_events` and the hourly rollup.
- `backend/app/services/sampling.py`: hash-based trip sampling and per-cell daily quota.
- `backend/app/services/delay_store.py`: event building, upsert, partitions, occurred sweep, rollup refresh, pruning.
- `backend/app/services/training_data.py`: stratified training sampler.
- `backend/app/services/readiness.py`: data readiness report (`python -m scripts.data_readiness`).
- `backend/app/ingestion.py`: snapshot collection, housekeeping and run status.
- `frontend/src/App.tsx`: dashboard pages, map, filters and data states.

All stored observation timestamps are UTC. Budapest local time is applied only for display and calendar analytics. Missing values remain null. Spatial queries currently use coordinates without PostGIS; no spatial database extension is required.
