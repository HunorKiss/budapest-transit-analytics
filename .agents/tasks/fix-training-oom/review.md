# Review: make delay-model training memory-bounded (fix exit-137 OOM)

Commit reviewed: `e3c5aa0` "fix: make delay-model training memory-bounded on full dataset".

Note on the diff base: in this repo only the files each task touches are tracked by git. `backend/app/ml.py`, `backend/scripts/train_model.py`, `backend/tests/test_ml.py` and `docs/ML_METHODOLOGY.md` are first committed in `e3c5aa0`, so `HEAD~1...HEAD` renders them as new files rather than as edits to a prior tracked version. The prior versions existed only in the working tree and are not recoverable through git, so I reviewed the final committed state against the task's required contracts.

## Both OOM contributors addressed

1. Dense one-hot blowup removed. `train_rows` now encodes with `DictVectorizer(sparse=True, dtype=np.float32)` and feeds the resulting CSR matrix straight into `ExtraTreesRegressor` (`ml.py:116-127`). The forest trains on sparse input (sklearn trees use an internal CSC conversion, not a full dense materialization), so the ~832k × ~5.4k dense float matrix is never built. Feature dicts are produced by a generator (`_row_features(r) for r in valid[:split]`) rather than a fully materialized list, so per-row feature dicts are not all held at once. `n_jobs=1` prevents parallel workers from each copying the large sparse matrix.

2. DB read streamed. `scripts/train_model.py` replaces the all-rows `db.scalars(select(...)).all()` with a `select(...).order_by(observed_at).execution_options(yield_per=FETCH_CHUNK_SIZE)` iterator (`_iter_rows`), building one lightweight feature-source dict per row lazily. Chronological ordering is preserved at the SQL level and re-asserted by `train_rows`' own sort.

The remaining in-memory structure is the list of lightweight source dicts that `train_rows` must hold to perform the global chronological sort that the split depends on. The task explicitly anticipates this ("train_rows sorts by observed_at; split depends on it"), and the cost (hundreds of MB of small dicts) is orders of magnitude below the dense-matrix blowup that caused the OOM. This is an acceptable, bounded design.

## Contracts verified intact

- MINIMUM_ROWS gate: `>= 500`, returns `{available: False, reason, sample_count}` when unmet (`ml.py:104-110`). `test_minimum_rows_gate_reports_sample_count` confirms shape and that no artifact is written.
- Chronological split: `chronological_split` reserves the latest 20%, no shuffle, guards empty splits with `max(1, min(len-1, ...))`; invalid fractions raise. Covered by `test_chronological_split_reserves_latest_fraction_without_shuffle` and `test_chronological_split_rejects_invalid_fraction`.
- Baseline = mean of training targets (`baseline_value = float(np.mean(train_y))`); artifacts written only when `model_mae < baseline_mae`. Both paths covered: `test_training_saves_a_candidate_that_beats_baseline` and `test_training_does_not_save_when_candidate_fails_baseline` (verifies `available: False`, `metrics` present, and no files written).
- Artifacts on success: `delay_model.joblib` (`{model, encoder, version}`) and `evaluation.json` with all required keys — available, version, trained_at, sample_count, metrics (mae_seconds, rmse_seconds, r2, baseline_mae_seconds, validation_count, model_beats_baseline) and by_route / by_vehicle_type / by_hour breakdowns (`ml.py:131-167, 174-188`).
- predict() / model_status() round-trip: encoder changed to sparse DictVectorizer; both the save path and the load/predict path apply `_as_int32_csr` consistently (`ml.py:124-125, 234`). `_as_int32_csr` narrows CSR index arrays to int32, which the commit notes sklearn forests require for sparse input; applied on fit, validation transform, and predict. `test_predict_round_trips_with_saved_sparse_artifact` exercises the full saved-artifact round trip. API callers (`api.py` model-status and /predictions/delay) match the unchanged function signatures.
- Weather hour-join preserved: `_iter_rows` keys hourly weather by `observed_at.replace(minute=0, second=0, microsecond=0)` after UTC-normalizing (`train_model.py:_iter_rows`); `make_features` UTC → Europe/Budapest handling intact.
- CLI unchanged: `python -m scripts.train_model`, no args; `main()` signature preserved.
- AGENTS.md: ML logic remains in `app/ml.py`; UTC/Europe-Budapest handling intact; no fabricated performance (metrics computed on holdout, gated by baseline); `.gitignore` excludes `ml/artifacts/*`, `*.db`, `data/raw`, `.env`; `git ls-files` confirms no joblib/evaluation.json/db/env committed.

## Test and lint evidence

Recorded in the commit message (not re-run here, per instructions):
- `cd backend && python -m pytest` → 20 passed. Independently confirmed the suite contains 20 `test_` functions (8 in the new `test_ml.py`).
- `ruff check app tests scripts` → All checks passed.

The new `test_ml.py` covers every scenario the task requires: MINIMUM_ROWS gate, chronological split (incl. invalid fraction), streaming iterable input, beats-baseline save path, does-not-beat no-save path, and predict() round-trip with the sparse artifact.

## Minor observations (non-blocking)

- `by_vehicle_type` keyer uses `str(row.get("vehicle_type", "unknown"))`; because `train_model.py` always sets the `vehicle_type` key (possibly `None`), an unknown type is grouped under the label `"None"` rather than `"unknown"`. This only affects a breakdown label, not availability, metrics, or any required contract. Not a blocker.

## Verdict

No material blockers found. Both OOM contributors are genuinely addressed, all stated contracts hold, the save/load encoder change is consistent across train/predict, and the required fixture tests exist with recorded passing evidence.

APPROVED.
