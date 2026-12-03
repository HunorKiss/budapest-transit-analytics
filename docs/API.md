# API

FastAPI serves interactive OpenAPI docs at `/docs` and schema at `/openapi.json`.

Base path: `/api/v1`

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Process health |
| GET | `/vehicles?line={route_id}` | Latest positions observed within 10 minutes |
| GET | `/routes` | Imported route catalogue |
| GET | `/stops` | Geocoded imported stops |
| GET | `/analytics/overview` | Vehicle freshness and observed delay summary |
| GET | `/analytics/delays?route_id=...&start_date=...&end_date=...&limit=100` | Recent observations with route/date filters |
| GET | `/analytics/delays/by-line` | Average/median/max seconds, sample count and punctuality rates |
| GET | `/analytics/delays/by-stop` | Stop aggregates with route/date filters |
| GET | `/analytics/delays/by-hour` | Budapest-local hourly aggregates and weekday filter |
| GET | `/analytics/delays/by-date` | Budapest-local daily trend aggregates for the selected date range |
| GET | `/weather/current` | Cached current Open-Meteo response |
| GET | `/weather/history?start_date=...&end_date=...` | Open-Meteo hourly archive (up to 32 days) |
| GET | `/predictions/delay?route_id=...&stop_id=...&at=...` | Prediction from a validated model artifact |
| GET | `/predictions/model-status` | Honest model readiness state |
| GET | `/system/data-status` | BKK configuration and observation freshness |

Empty arrays and `null` statistics indicate no observations. The app never substitutes a zero delay. Provider errors return a safe 503 message; API keys are not returned to callers.
