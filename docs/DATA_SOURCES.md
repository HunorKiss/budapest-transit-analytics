# Data sources

## BKK OpenData

BKK OpenData is the primary transit provider. Attribute BKK content as **“Data source: BKK Zrt., CC BY 4.0”**. The backend accepts `BKK_API_KEY`; the key is passed only to the official GTFS-Realtime host as a query parameter and must never be set in a frontend variable. No API key is required for the application to start, but realtime ingestion will be unavailable until configured.

Realtime feeds currently consumed: `VehiclePositions.pb` and `TripUpdates.pb`. Alerts is part of the provider specification but is not yet stored. The collector defaults to 15 seconds and refuses intervals below 5 seconds. Missing or unmatched identifiers remain missing. Live snapshots do not provide a historical backfill; the application builds history prospectively while collection runs.

Static GTFS import takes an official ZIP URL and stores routes, stops, trips, stop times, recurring service calendars and date exceptions. Downloaded data is not committed. The official BKK listing publishes the [FUTÁR OpenAPI document](https://opendata.bkk.hu/docs/futar-openapi.yaml). FUTÁR is not called because GTFS and GTFS-Realtime already provide the selected route/stop catalogue, vehicle positions and trip updates; add FUTÁR only for a distinct capability.

## Open-Meteo

Current weather is requested from `https://api.open-meteo.com/v1/forecast` at Budapest coordinates, with `Europe/Budapest` timezone and configured TTL caching. Hourly normalization supports temperature, apparent temperature, precipitation/rain/snowfall, wind speed/gust, humidity, cloud cover and weather code. `/weather/history` reads the archive and `python -m scripts.import_weather START END` stores hourly rows for model training.

Open-Meteo provides attribution and usage terms at [open-meteo.com](https://open-meteo.com/en/terms). Their standard free API is intended for non-commercial use; verify terms and licensing before production/commercial use. Weather data by Open-Meteo.

References: [BKK OpenData sources](https://opendata.bkk.hu/data-sources), [Open-Meteo forecast](https://open-meteo.com/en/docs), [Open-Meteo historical weather](https://open-meteo.com/en/docs/historical-weather-api).
