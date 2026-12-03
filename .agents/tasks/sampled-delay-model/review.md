# Review — sampled/smaller delay model

Commit: `b3c1b00` "perf: sample recent rows and shrink delay model so training finishes on CPU"
Diff reviewed: `git diff HEAD~1...HEAD` — `backend/app/ml.py`, `backend/tests/test_ml.py` (157 insertions, 13 deletions).

## Verdict: APPROVED

No blockers found. The change meets the approved task and preserves every stated contract.

## Must-have verification

**Bounded row cap, applied before the split, no leakage.**
`MAX_TRAINING_ROWS = 150_000` (ml.py:24), easy to see/change. After the `MINIMUM_ROWS`
gate, `valid` is chronologically sorted (`valid.sort(key=... observed_at)`, ml.py:152) and the
tail is kept: `valid = valid[-MAX_TRAINING_ROWS:]` (ml.py:163). The chronological split runs on
the capped `valid` afterwards (ml.py:166), so there is no time leakage — the validation tail is the
most recent slice of the sampled window.

**Smaller model, sparse path preserved.**
`ExtraTreesRegressor(n_estimators=80, min_samples_leaf=10, max_depth=18, max_features="sqrt",
random_state=42, n_jobs=1)` (ml.py:177-184) — n_estimators cut from 250 to 80, min_samples_leaf
raised 5→10, depth and feature count now bounded, `n_jobs=1` kept. Still a legitimate regressor.
The sparse CSR path is intact: `DictVectorizer(sparse=True)` + `_as_int32_csr(...)` on both fit and
transform (ml.py:170-175); no dense materialization. stop_id cardinality reduction is implemented
and documented (`MAX_STOP_CARDINALITY = 400`, ml.py:33; `_top_stops` ml.py:127; bucketing in
`make_features` ml.py:57-61). `known_stops` is derived from the training portion only
(`_top_stops(valid[:split])`, ml.py:168) — no peeking at the validation tail.

**Contracts preserved.**
- `MINIMUM_ROWS = 500` gate returns `{available, reason, sample_count}` unchanged (ml.py:154-159).
- Baseline = `float(np.mean(train_y))` (ml.py:187).
- Publish gate: returns `{available: False, reason, sample_count, metrics}` and writes nothing when
  the candidate does not beat baseline (early return at ml.py:229-235, before `joblib.dump`).
- Two artifacts: `delay_model.joblib` carries `model`, `encoder`, `version` (plus additive
  `known_stops`) (ml.py:239-246); `evaluation.json` written with the same report keys including
  `by_route`/`by_vehicle_type`/`by_hour` (ml.py:201-227, 255).
- predict()/model_status() round-trip: `predict` passes `artifact.get("known_stops")` into
  `make_features` and transforms via `_as_int32_csr` (ml.py:300-310). `make_features` keeps original
  behaviour when `known_stops is None`, so ad hoc callers are unaffected.
- Weather hour-join and CLI (`backend/scripts/train_model.py`) are unchanged in this commit
  (last touched in e3c5aa0). `MODEL_VERSION` bumped to `delay-extra-trees-v3-sampled`; no stale
  references to the old version remain (frontend reads `model_version` dynamically).

**Fixture-based tests (synthetic, no live DB).**
`test_ml.py` adds `test_sampling_cap_limits_rows_and_keeps_most_recent`,
`test_sampling_cap_discards_oldest_rows`, `test_stop_cardinality_bucketing_round_trips` (trains then
`predict()` for an unseen stop that must bucket to "other"), and
`test_make_features_buckets_unknown_stop_against_known_set`. Existing coverage retained for the
MINIMUM_ROWS gate, chronological split, baseline-beating save vs does-not-beat no-save, and the
sparse predict round-trip.

**Key acceptance (recorded run, not re-run here).**
Commit message records: `python -m pytest` → 24 passed; `ruff check app tests scripts` → clean;
real training `docker compose exec -T api python -m scripts.train_model` completed in 21.38s,
exit 0 (no OOM/137); result `available=True`, `sample_count=150000`, `model_beats_baseline=True`,
`mae_seconds=104.6788` vs `baseline_mae_seconds=105.0474`, `rmse_seconds=404.95`, `r2=0.0328`,
`validation_count=30000`. Metrics are internally consistent (30k = 0.2 × 150k split). Artifacts
present in the api container; `GET /api/v1/predictions/model-status` → `available=true`.

**No fabrication / no committed DB or artifacts.**
Only `ml.py` and `test_ml.py` are in the diff. `git ls-files` shows no tracked
`delay_model.joblib`, `evaluation.json`, `.env`, or local DB.

## Non-blocking observations (not findings)
- The two sampling-cap tests assert only `sample_count == cap`; they confirm the cap size but do
  not independently prove the retained rows are the most-recent tail. The production slice
  `valid[-MAX_TRAINING_ROWS:]` demonstrably takes the tail, so this is a test-strength nit, not a
  correctness issue.
- The model beats baseline by a thin margin (MAE 104.68 vs 105.05, r2≈0.033). This is an honestly
  reported, legitimately passing result and aligns with the user's explicit preference for a
  good-enough model that trains in minutes.
