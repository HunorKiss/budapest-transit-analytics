# Project instructions

## Project goal
Build Budapest Transit Analytics as a reliable, data-driven application. Prefer official BKK and Open-Meteo data. Never fabricate observations, vehicle positions, delays, or model performance. Keep provider credentials on the backend and redact them from logs.

## Architecture
- Keep API handlers thin; put provider access, GTFS parsing, delay calculations, analytics, and ML in focused service modules.
- Normalize timestamps to UTC for storage and use `Europe/Budapest` for local display and calendar filters.
- Use the configured `DELAY_THRESHOLD_SECONDS` for delay classification; the default on-time window is ±60 seconds.
- Treat missing delay as unknown, not zero. Use GTFS-Realtime delay/timestamps and static GTFS schedules; never infer delay from position alone.
- External provider access must have timeouts, validation, and testable behavior without live credentials.
- Keep schema changes in migrations and configuration in environment variables. Do not commit `.env`, secrets, local databases, raw feeds, or generated artifacts.

## Development workflow
- Follow the milestones and acceptance criteria in `docs/IMPLEMENTATION_PLAN.md`.
- Before adding dependencies, verify they are needed and compatible with supported Python/Node versions.
- Add tests for data parsing, delay rules, API behavior, and frontend states. Tests must use fixtures or mocks, not live credentials.
- Run the relevant checks after implementation and report actual results; never claim unrun checks passed.
- Keep README and technical documentation aligned with implemented behavior and known limitations.
- Do not expose BKK API keys through Vite/client variables or return them in error responses.

## Data attribution
Attribute BKK source data as: “Data source: BKK Zrt., CC BY 4.0”. Document Open-Meteo as a weather data provider and link its terms/attribution guidance.
