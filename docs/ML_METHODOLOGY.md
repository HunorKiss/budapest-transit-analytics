# Machine learning methodology

The API reports predictions unavailable until training produces a candidate that beats its chronological baseline. This prevents unsupported accuracy claims and keeps predictions separate from measurements.

## Training workflow

Run `cd backend && python -m scripts.train_model`. The training script streams eligible delay observations from the database in chronological chunks instead of loading the full table into memory. The workflow sorts those observations by timestamp and reserves the latest 20% as a holdout. It trains an ExtraTreesRegressor through DictVectorizer using route, stop, GTFS route type, stop sequence, cyclical local hour/day, weekend/peak/month and matched hourly weather. The high-cardinality route/stop one-hot columns are kept in a sparse matrix and the estimator trains directly on that sparse input, so the dense one-hot matrix is never materialized and training stays memory-bounded on large datasets. The baseline is the mean delay in the training period.

The evaluation report includes MAE, RMSE, R² when defined, and validation MAE by route, vehicle type and local hour. The model artifact is saved only if candidate MAE beats baseline MAE on the holdout. Historical delay aggregates are not used as features, preventing future target leakage. Imported weather is matched to observation hour; missing weather is identified with a separate feature.

The API requires at least 500 observations and a passing evaluation artifact before returning a prediction. `/predictions/delay` combines requested time and route/stop with an Open-Meteo hourly forecast when available. Responses use a distinct `predicted_delay_seconds` field, prediction issue time and model version. No confidence interval is returned. No live observations or model artifact are bundled, so the feature remains unavailable until the local dataset passes evaluation. Trip-grouped validation and ongoing performance monitoring are recommended before production use.
