# Streaming, batched GTFS static import to bound peak memory

The GTFS static importer is rewritten so the full official Budapest feed imports without exhausting memory. CSV members are read row by row out of the zip via `csv.DictReader` over the archive's streaming reader, mapped to plain dicts by per-table generators, and written with `bulk_insert_mappings` in fixed 5000-row batches instead of building millions of ORM objects up front. `download_and_import` streams the compressed feed to a temp file while computing SHA-256 incrementally, so neither the download nor any decompressed table is ever fully held in memory. The replace semantics, FK-safe delete order, required-file validation, after-midnight time handling, optional calendar files, feed fingerprint, and summary keys are all preserved, and the CLI contract is untouched.

Watch for: the public `import_gtfs_zip(content: bytes, ...)` still takes the whole zip in memory, so only the `download_and_import` path is truly low-peak — acceptable because the CLI uses only that path (confirmed). A file-descriptor leak exists on the download error path (likely). The streaming generators each re-open the archive member, which is correct but means the single `ZipFile` handle is shared across generators (confirmed, safe).

**Verdict**: APPROVED

## High-level view

The memory fix rests on two independent streams. The download no longer calls `response.read()`; it iterates `aiter_bytes` into a temp file and folds each chunk into a running SHA-256, so the compressed payload never lands in RAM as one blob. The import side opens each CSV member as a streaming reader and pulls rows through `csv.DictReader`, so the largest tables (`stop_times.txt`, `trips.txt`) are consumed lazily rather than materialized into lists.

Batching is a thin accumulator: `_bulk_insert` buffers at most `_BATCH_SIZE` mapping dicts, flushes them through `bulk_insert_mappings`, and clears. Because `bulk_insert_mappings` bypasses the ORM identity map, the session does not accumulate per-row state across batches, which is what actually keeps the floor flat for a ~6M-row feed. The batch size is read from the module global at call time, which is also what lets the test shrink it.

The import stays one logical transaction: all six tables are deleted in FK-safe order, every table is streamed in, and a single `commit` at the end makes the replace atomic. Required-file validation runs before any delete, so a malformed archive cannot wipe existing data. The summary dict returns exactly the seven required keys.

Two gaps are worth a reviewer's attention. `import_gtfs_zip` keeps a `bytes` signature, so a caller handing it the full feed still peaks at the whole zip in memory; the OOM-prone CLI path avoids this by using `download_and_import`, but the in-memory entry point is not itself memory-bounded. And on the download path a raised `raise_for_status()` leaves the `mkstemp` descriptor unclosed before cleanup.

<details>
<summary>Issues (3)</summary>

1. **In-memory entry point not bounded** — `import_gtfs_zip(content: bytes, ...)` holds the entire zip in memory and hashes it in one pass; only `download_and_import` is low-peak. Fine for the current CLI (which uses the streaming path), but if any HTTP handler or future caller feeds the full feed through `import_gtfs_zip`, the OOM returns. Consider documenting it as the small/test path or having it accept a stream. (likely)
2. **FD leak on download error** — in `download_and_import`, `tempfile.mkstemp()` returns an open fd that is only wrapped in `os.fdopen` after `response.raise_for_status()`; if the request fails, the `finally` unlinks the path but never closes the fd. Open the fd (or use `NamedTemporaryFile`) before the request, or close it explicitly. (likely)
3. **Stricter `_gtfs_time` validation** — the rewrite now rejects `minutes>=60`/`seconds>=60` with `ValueError`, which aborts the whole import on a single malformed cell. Confirm the official feed never carries such values, or the stricter check could turn a one-row defect into a failed import where the old behavior may have tolerated it. (possible)

</details>

<details>
<summary>Details</summary>

## Streaming the two large tables

The core of the memory fix is that `stop_times.txt` and `trips.txt` are never turned into lists. `_rows` opens the member with `archive.open(name)` and wraps it in `TextIOWrapper(..., encoding="utf-8-sig")`, then yields from `csv.DictReader`. `csv.DictReader` pulls one line at a time off the underlying reader, and `zipfile`'s reader decompresses on demand, so a 6M-row `stop_times.txt` is consumed in a constant-size window. The per-table `_*_mappings` generators sit on top and yield dicts lazily, so nothing upstream of `_bulk_insert` ever holds more than one row.

`_bulk_insert` is the only place rows accumulate, and it caps the buffer at `_BATCH_SIZE` (5000) before flushing through `bulk_insert_mappings` and clearing. The important property is that `bulk_insert_mappings` does not register persistent instances in the session's identity map, so unlike per-row `session.add(Model(...))` the session does not grow linearly with the feed. That is what makes the claim "peak memory bounded for ~6M rows" plausible: the live set is one CSV row plus at most 5000 buffered dicts plus the batch SQLAlchemy is currently emitting.

```
zip member ─stream→ DictReader ─row→ _*_mappings ─dict→ _bulk_insert
                                                          │ buffer ≤ 5000
                                                          └─flush→ bulk_insert_mappings
```

## Atomic replace and validation order

`_import_from_zip` reads the member list once, checks the four required files (`routes`, `stops`, `trips`, `stop_times`) against it, and raises before touching the database if any are missing. That ordering matters: validation precedes the deletes, so a bad archive cannot leave the schedule tables emptied. Deletes run in FK-safe order (StopTime, Trip, CalendarException, CalendarService, Stop, Route), all inserts stream in, and a single `db.commit()` at the end makes delete+insert one logical import. Provider identifiers are carried through verbatim as primary keys. `calendar.txt` and `calendar_dates.txt` are gated on presence and contribute 0 to the summary when absent.

## Download path: stream to disk, hash incrementally

`download_and_import` replaces a read-it-all download with `client.stream("GET", url)` plus `aiter_bytes(1 MiB)`, writing each chunk to the temp file and feeding it to a running `hashlib.sha256`. The compressed feed is therefore never a single in-memory blob, and the fingerprint is computed without a second pass over the bytes. Timeout (90s) and `follow_redirects=True` are set on the client, satisfying the AGENTS.md requirement that provider access have timeouts.

The temp file is created with `tempfile.mkstemp()`, which returns an already-open file descriptor. That fd is only adopted by `os.fdopen` inside the response context, after `response.raise_for_status()`. If the server returns an error status, `raise_for_status()` raises, control jumps to `finally`, and `os.unlink(zip_path)` removes the path — but the original integer fd is never closed. On a long-lived process doing repeated imports this leaks descriptors on every failed fetch. Opening the fd immediately (or switching to `NamedTemporaryFile(delete=False)`) closes the gap.

`import_gtfs_zip` keeps the `content: bytes` signature and writes those bytes to a temp file before delegating to the same `_import_from_zip`. The import half is fully streamed, but the function has already accepted the entire zip in memory and hashes it in one `hashlib.sha256(content)` call. For the ~hundreds-of-MB official feed that is a real peak, so this entry point is not itself memory-bounded. It is acceptable only because the CLI (`scripts/import_gtfs.py`, one positional URL) routes through `download_and_import`; `import_gtfs_zip` survives as the in-memory/test path. Worth a docstring note or a stream-accepting overload so a future HTTP handler does not reintroduce the OOM by calling it with a full body.

## After-midnight time handling

`_gtfs_time` keeps the GTFS semantics where hours may exceed 23: `25:01:00` becomes `90060` seconds past local midnight, and `scheduled_stop_timestamp` adds that to `Europe/Budapest` midnight before converting to UTC, so a 25:01:20 stop on 2026-12-28 resolves to `2026-12-29T00:01:20+00:00`. Storage is UTC and the calendar/exception filtering uses the local service day, matching the AGENTS.md timezone rule. The rewrite also tightened validation to reject `minutes>=60` or `seconds>=60`; since a single bad cell now raises and aborts the whole import, confirm the official feed never contains such values, otherwise a tolerant-before/strict-now change could fail an import that previously succeeded.

## Test coverage

`test_gtfs_import_batches_rows_and_persists_counts` is the one that genuinely exercises batching: it monkeypatches `gtfs._BATCH_SIZE` to 7 and builds a feed with 20 trips × 5 stops = 100 stop_times, forcing ~15 batch flushes through the `_bulk_insert` loop rather than a single pass. Because `_bulk_insert` reads the module global at call time, the monkeypatch takes effect. It asserts every summary count, asserts the summary key set is exactly the required seven, and — the part that matters — re-queries each table with `func.count()` to prove rows actually landed in the DB rather than being merely counted in the return value. `test_gtfs_import_supports_after_midnight_times_and_is_repeatable` covers the 25:01 conversion, idempotent re-import (same SHA-256, no duplicate rows via the replace path), and both the `exception_type` 1 and 2 branches of `scheduled_stop_timestamp`.

Not tested: the `download_and_import` streaming path (no mocked HTTP transport, so the chunked write + incremental hash + fd handling are unexercised); the missing-required-file `ValueError`; a feed with `calendar.txt`/`calendar_dates.txt` absent (the optional-file 0-count branch); and any multi-batch run large enough to show the memory profile is actually flat rather than merely correct. The recorded run reports 12 passed / ruff clean, which is consistent with these two tests plus the pre-existing suite; per instructions the suites were not re-run.

</details>

<details>
<summary>File map</summary>

- `backend/app/services/gtfs.py` — new streaming/batched importer: `_rows`, `_bulk_insert`, per-table `_*_mappings` generators, `_import_from_zip`, `import_gtfs_zip`, async `download_and_import`, plus preserved `_gtfs_time` and `scheduled_stop_timestamp`.
- `backend/tests/test_gtfs.py` — fixture-built feeds; one test for after-midnight + idempotent replace, one that shrinks `_BATCH_SIZE` and asserts counts land in the DB across multiple batches.

Full diff: `git show 7864c33 -- backend/app/services/gtfs.py backend/tests/test_gtfs.py`

</details>
