# Implementation Plan — Phase 4: Worker Implementation for Page Downloads

## Overview

These tasks implement the download loop described in `design.md`: the worker validates the Redis
connection once, then repeatedly dequeues one job at a time, downloads the HTML at the job's
`link` over HTTP, and writes it to the job's `disk_path`. A single job's failure (bad HTTP
status, network error, timeout, or filesystem error) is logged and skipped so the loop keeps
going. The worker is long-running: on an empty-queue timeout it logs and keeps waiting, stopping
only on Ctrl+C (clean exit 0).

Build order: the pure download-and-save logic in `worker/download.py` first (with its data
models), then its unit tests, then the config extension (`worker/config.py` adding
`--http-timeout`), then the consumption loop in `worker/__main__.py`, then loop/end-to-end tests,
then a final verification. All tests use `fakeredis` and a mocked HTTP getter with a bounded loop,
so the suite stays offline, fast, and terminating.

## Tasks

- [x] 1. Implement the download-and-save logic in `worker/download.py`
  - Define `DownloadResult(link, disk_path, ok, status_code=None, error=None)` (frozen) and `DownloadError(Exception)` carrying `link`, `disk_path`, and the cause.
  - Define `HttpGet = Callable[[str, float], requests.Response]` and `default_http_get(url, timeout)` wrapping `requests.get(url, timeout=timeout)`.
  - Implement `save_content(disk_path, content: bytes)`: `Path(disk_path).parent.mkdir(parents=True, exist_ok=True)` then a binary write (overwrite), so stored bytes equal `content`.
  - Implement `download_job(job, http_timeout, *, http_get=default_http_get) -> DownloadResult`: GET `job["link"]` with `http_timeout`; a status in 200–299 is success → `save_content(job["disk_path"], response.content)` and return `ok=True`; a non-2xx status raises `DownloadError` (report `link` + status, write no file); a `requests.RequestException` (network error / timeout) raises `DownloadError` (report `link` + cause, write no file); an `OSError` while writing raises `DownloadError` (report `disk_path` + cause).
  - No import from `common.queue`; `http_get` injectable.
  - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 4.1, 4.2, 4.3, 4.4, 4.5, 8.1, 8.2, 8.3_

- [x] 2. Write download unit tests in `tests/test_download.py`
  - Success: a mocked getter returns a 200 response with known bytes; `download_job` writes those bytes to a `tmp_path` `disk_path`, creating missing parent directories; file content equals the mocked bytes.
  - Overwrite: writing to an existing file replaces its contents with the new download.
  - Non-2xx (e.g. 404): raises `DownloadError`; no file is written.
  - Network error / timeout: a getter raising `requests.ConnectionError` / `requests.Timeout` raises `DownloadError`; no file is written.
  - Filesystem error: a `disk_path` whose parent is an existing file raises `DownloadError` reporting the `disk_path`.
  - Timeout pass-through: the mocked getter records it was called with the configured `http_timeout`.
  - Run with `pytest`; no network, no live Redis; saves under `tmp_path`.
  - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.8, 3.2, 4.3, 4.5_

- [x] 3. Add `worker/config.py` with the HTTP-timeout flag
  - Define `DEFAULT_HTTP_TIMEOUT = 10.0` and `WorkerConfig(Config)` (frozen) adding `http_timeout: float = DEFAULT_HTTP_TIMEOUT`.
  - Implement `load_worker_config(argv=None) -> WorkerConfig`: reuse `common.config.build_arg_parser`, add `--http-timeout` (`type=float`, default from `HTTP_TIMEOUT` env or `DEFAULT_HTTP_TIMEOUT`), parse, and return a `WorkerConfig` carrying the inherited connection/dequeue fields plus `http_timeout`.
  - Keep the shared parser and its env/default precedence unchanged; `create_client(config)` must work with `WorkerConfig` (it is a `Config`).
  - _Requirements: 6.1, 6.2, 6.3_

- [x] 4. Implement the consumption loop in `worker/__main__.py`
  - `process_job(job, http_timeout, log, *, http_get) -> bool`: log the `link` at INFO; call `download_job`; on success log `link` + `disk_path` and return True; on `DownloadError` log at error level with `link` and cause and return False; never raise.
  - `run_loop(client, config, log, *, should_continue=lambda: True, http_get=default_http_get)`: while `should_continue()`, `dequeue(client, config.queue_name, config.dequeue_timeout)`; `None` → log "queue empty" and continue; `MessageValidationError` → log with cause and continue (no download); a job → `process_job`; a job failure never stops the loop.
  - `main(argv=None) -> int`: `load_worker_config` → `setup_logging("worker", ...)` → `create_client` → `validate_connection` (log error and return 1 on failure, before any dequeue) → `run_loop`; catch `KeyboardInterrupt`, log, and return 0.
  - _Requirements: 1.1, 1.2, 1.3, 2.1, 2.2, 2.3, 2.4, 5.1, 5.2, 5.3, 6.4, 6.5, 7.1, 7.2, 7.3, 7.4_

- [x] 5. Write loop and end-to-end worker tests in `tests/test_worker_loop.py`
  - Preload a `fakeredis` queue with N valid jobs; run `run_loop` bounded to N iterations (injected `should_continue`) with a mocked getter; assert all N files are written under `tmp_path`.
  - Push a malformed payload directly onto the list; assert it is logged and skipped and a following valid job is still processed.
  - A job whose getter fails (bad status or exception) is logged and skipped; a following valid job is still processed.
  - `main` with the client factory patched so `validate_connection` fails returns non-zero and performs no dequeue.
  - Empty queue: `dequeue` returns `None`; the bounded loop logs empty and writes nothing.
  - Run with `pytest`; no network, no live Redis.
  - _Requirements: 9.1, 9.2, 9.6, 9.7, 9.8, 1.2, 2.3, 2.4, 5.3_

- [x] 6. Verify the full Phase 4 functional output
  - Run `pytest` and confirm all Phase 1–4 tests pass with no live Redis and no network.
  - Confirm `python -m worker --help` lists `--http-timeout` and the inherited connection/dequeue flags and exits 0; an invalid flag exits non-zero.
  - Confirm that with no Redis running `python -m worker` fails fast (logs a connection error and exits non-zero) without attempting a download.
  - _Requirements: 9.8, 6.4, 6.5, 1.2_

## Task Dependency Graph

```
1 (download.py) ──┬─▶ 2 (download unit tests)
                  └─▶ 4 (__main__ loop)

3 (worker/config) ──▶ 4 (__main__ loop)

4 (__main__) ──▶ 5 (loop/e2e tests) ──▶ 6 (verify)
```

Dependencies:
- **1** (download logic + models) depends on `requests` (declared) only.
- **2** (unit tests) depends on **1**.
- **3** (worker config) depends on `common/config.py` (existing); independent of **1**.
- **4** (`__main__` loop) depends on **1** (download) and **3** (config).
- **5** (loop/end-to-end tests) depends on **4**.
- **6** (verification) depends on **4** and **5**.

```json
{
  "tasks": {
    "1": { "dependsOn": [] },
    "2": { "dependsOn": ["1"] },
    "3": { "dependsOn": [] },
    "4": { "dependsOn": ["1", "3"] },
    "5": { "dependsOn": ["4"] },
    "6": { "dependsOn": ["4", "5"] }
  },
  "waves": [
    { "id": 0, "tasks": ["1", "3"] },
    { "id": 1, "tasks": ["2", "4"] },
    { "id": 2, "tasks": ["5"] },
    { "id": 3, "tasks": ["6"] }
  ]
}
```

## Notes

- **Reuses Phase 1:** no new queue or message code; `common.queue.dequeue` (BRPOP + parse),
  `create_client`, `validate_connection`, `common.messages`, and `common.logging_setup` are used
  as-is. `common/config.py` is not modified; `worker/config.py` extends the shared parser like
  `master/config.py` did in Phase 3.
- **Offline, fast, terminating tests:** all tests use `fakeredis`, a mocked HTTP getter, and a
  bounded `should_continue`, so no server, no network, and no infinite loop.
- **Download logic is Redis-free:** `download_job` takes a job dict, a timeout, and an injectable
  getter, so it is unit-testable in isolation (`tests/test_download.py`).
- **Confirmed decisions:** long-running worker (empty-queue timeout logs and keeps waiting, stops
  only on Ctrl+C with exit 0); binary verbatim write so the saved file equals the download;
  status 200–299 is success and any other status is a reported failure with no file written;
  skip-and-log per job. Download retries, re-enqueue, and multiple workers are deferred to Phase 5;
  summaries/monitoring to Phase 6.
```
