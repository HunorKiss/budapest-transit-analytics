# Testing

Backend tests run offline with fixtures and mocks:

```bash
cd backend
python -m pytest
ruff check app tests scripts
```

Frontend checks:

```bash
cd frontend
npm run typecheck
npm run lint
npm test
npm run build
```

The backend suite covers delay thresholds, GTFS-Realtime vehicle/trip normalization, Budapest timezone normalization, repeatable GTFS import with calendar-aware schedule matching, delay aggregates, chronological ML split/features and health/model-status endpoints. The frontend suite checks that missing delay is distinct from zero. Integration tests against live provider credentials are excluded. Playwright end-to-end coverage has not yet been added.
