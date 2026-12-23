# Design Document — Phase 4: Worker Implementation for Page Downloads

## Overview

Phase 4 turns the worker from the Phase 1 one-shot demo into a running download loop. A single
`python -m worker` process validates the Redis connection once, then repeatedly dequeues one job
at a time, downloads the HTML at the job's `link` over HTTP, and writes the content to the job's
`disk_path`. A single job's failure (bad HTTP status, network error, timeout, or filesystem
error) is logged and skipped so the loop keeps going. The functional output is that pages the
master scheduled are downloaded and persisted to the correct folders.

The design adds one small module, `worker/download.py`, holding the pure download-and-save logic
(HTTP GET + write to disk), and `worker/config.py`, a thin extension of the shared parser that
adds an HTTP-timeout flag. The entry point `worker/__main__.py` gains the consumption loop. No
new third-party dependency beyond `requests` (already declared): it reuses `common/queue.py`
(`create_client`, `validate_connection`, `dequeue`), `common/messages.py`, `common/config.py`,
and `common/logging_setup.py`.

### Design principles
- **Reuse Phase 1:** no new queue or message code; `dequeue` already parses and validates jobs
  and raises `MessageValidationError` on a malformed payload.
- **Separate download from the loop:** `worker/download.py` knows nothing about Redis; it takes a
  job and a timeout and an injectable HTTP getter, so it is unit-testable offline.
- **Skip and continue:** one failed job is logged at error level and the worker moves on; it
  never aborts the loop — mirroring the per-item isolation of Phases 2–3.
- **Fail fast on misconfiguration:** validate the connection once up front; a dead Redis exits
  non-zero before any job is consumed.
- **Testable loop:** the loop takes an injectable stop condition and HTTP getter so tests run a
  bounded number of iterations with a mocked HTTP layer and `fakeredis`.
- **Functions over frameworks:** plain functions and one small result type, consistent with
  Phases 1–3.

## Architecture

```
            python -m worker (consume + download loop)
                                │
                                ▼
                  load_worker_config()  ── + --http-timeout ──▶ WorkerConfig
                                │
                                ▼
                 create_client(config) → validate_connection()
                                │   (fail fast: log + exit non-zero on failure)
                                ▼
                 ┌──────────────── run_loop ────────────────┐
                 │  dequeue(client, queue, dequeue_timeout)  │
                 │          │                                │
                 │   None (timeout) ─────▶ log "empty", loop │
                 │   MessageValidationError ▶ log, continue  │
                 │   job ─────────────────▶ process_job      │
                 │                             │             │
                 │                   download_job(job, …)    │
                 │                   ┌─────────┴─────────┐   │
                 │               success            failure  │
                 │             (write file)      (log error) │
                 │                   └─────────┬─────────┘   │
                 │                        log outcome, loop  │
                 └──────────────── stop? ────────────────────┘
                                │
                                ▼
                         return exit code
```

Data flow:
1. `load_worker_config` parses the shared connection flags plus `--http-timeout`.
2. Build the client and `validate_connection`; on failure log and return non-zero (Req 1).
3. `run_loop` repeatedly calls `dequeue`:
   - `None` → log empty-queue, continue (Req 2.3).
   - `MessageValidationError` → log with cause, continue (Req 2.4).
   - a job → `process_job`, which calls `download_job` and logs success or failure (Req 2.2, 5).
4. The loop continues until the injected stop condition says to stop (always "never stop" in
   production; bounded in tests).

## Data Models

New types live in `worker/download.py`. They are plain and consistent with Phases 1–3. The task
message is unchanged (Phase 1 contract: `{"link": str, "disk_path": str}`).

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class DownloadResult:
    """Outcome of downloading and saving one job."""
    link: str
    disk_path: str
    ok: bool
    status_code: int | None = None   # HTTP status when a response was received
    error: str | None = None         # human-readable cause when ok is False


class DownloadError(Exception):
    """Raised by download_job when a job cannot be fetched or saved.

    Carries the link, the disk_path, and the underlying cause so the loop can
    log a clear error and continue.
    """
```

| Model | Fields | Produced by | Consumed by |
|---|---|---|---|
| Task message | `{"link": str, "disk_path": str}` | Phase 1–3 master | `dequeue`, `download_job` |
| `DownloadResult` | `link`, `disk_path`, `ok`, `status_code`, `error` | `download_job` | `process_job` logging |
| `DownloadError` | `link`, `disk_path`, cause | `download_job` on failure | `process_job` (caught) |

The Downloader returns bytes from the HTTP response and writes them verbatim to disk (binary
write), so the saved file equals the downloaded content exactly regardless of encoding (Req 4.4).

## Components and interfaces

### `worker/download.py` — HTTP fetch and save to disk

```python
import logging
from pathlib import Path
from typing import Callable
import requests

HttpGet = Callable[[str, float], requests.Response]
# (url, timeout) -> Response; defaults to a thin wrapper over requests.get.

def default_http_get(url: str, timeout: float) -> requests.Response:
    """Issue an HTTP GET with the given timeout using requests."""
    return requests.get(url, timeout=timeout)

def download_job(
    job: dict,
    http_timeout: float,
    *,
    http_get: HttpGet = default_http_get,
) -> DownloadResult:
    """Download job['link'] and write it to job['disk_path'].

    Issues an HTTP GET to job['link'] with http_timeout (Req 3.1, 3.2). A
    status code in 200-299 is success; the body is written to disk_path,
    creating parent directories and overwriting any existing file (Req 4).
    A non-2xx status, a requests exception (network error / timeout), or a
    filesystem write error is a failure: raises DownloadError with link,
    disk_path, and the cause and writes no file on a fetch failure (Req 3.4,
    3.5, 4.5). http_get is injectable so tests mock the HTTP layer (Req 8.3).
    """

def save_content(disk_path: str, content: bytes) -> None:
    """Write content to disk_path, creating parent dirs, overwriting (Req 4.1-4.3).

    Uses Path(disk_path).parent.mkdir(parents=True, exist_ok=True) then a
    binary write so the stored bytes equal the downloaded content (Req 4.4).
    """
```

Behavior details:
- **HTTP GET (Req 3.1, 3.2):** `http_get(link, http_timeout)`; the timeout is always applied.
- **Status classification (Req 3.3, 3.4):** `200 <= status_code <= 299` is success. Any other
  status is a failure reporting `link` and `status_code`; no file is written. Implemented by
  checking `response.status_code` directly (not `raise_for_status`) so 3xx is also treated as a
  non-success for this project's purposes.
- **Network / timeout (Req 3.5):** a `requests.RequestException` (covers `ConnectionError`,
  `Timeout`, etc.) is caught and turned into a `DownloadError` reporting `link` and the cause; no
  file is written.
- **Save (Req 4):** on success, `save_content` creates parent directories with
  `mkdir(parents=True, exist_ok=True)` and writes bytes, overwriting an existing file. A
  filesystem `OSError` is caught and turned into a `DownloadError` reporting `disk_path` and the
  cause (Req 4.5).
- **No Redis dependency (Req 8.1, 8.2):** `download_job` takes only a job dict and a timeout (and
  the injectable getter); it imports nothing from `common.queue`.

### `worker/config.py` — worker CLI and HTTP timeout (new)

The shared `common.config.load_config` has no HTTP-timeout flag, and Phase 4 must not change the
shared parser. Following the Phase 3 pattern (`master/config.py` extended the shared parser),
`worker/config.py` builds on `common.config.build_arg_parser` and adds one flag:

```python
import os
from dataclasses import dataclass
from common.config import build_arg_parser, Config

DEFAULT_HTTP_TIMEOUT = 10.0   # seconds

@dataclass(frozen=True)
class WorkerConfig(Config):
    """Config plus the worker's HTTP timeout."""
    http_timeout: float = DEFAULT_HTTP_TIMEOUT

def load_worker_config(argv: list[str] | None = None) -> WorkerConfig:
    """Parse argv with the shared parser plus --http-timeout and return WorkerConfig.

    Precedence CLI flag > env var (HTTP_TIMEOUT) > default (10.0), consistent
    with common.config. Reuses build_arg_parser so the inherited connection and
    dequeue flags and their env defaults are unchanged (Req 6.1, 6.2).
    """
```

- `--http-timeout` (`type=float`, default from `HTTP_TIMEOUT` env or `DEFAULT_HTTP_TIMEOUT`):
  the HTTP request timeout in seconds (Req 6.3).
- `create_client(config)` works unchanged: `WorkerConfig` is a `Config` subclass, so it carries
  `redis_host`/`redis_port`/`queue_name`/`dequeue_timeout` (Req 6.2).
- `--help` and invalid flags are handled by argparse (Req 6.4, 6.5).

### `worker/__main__.py` — consumption loop (extended)

```python
from typing import Callable
from common.logging_setup import setup_logging
from common.messages import MessageValidationError
from common.queue import create_client, dequeue, validate_connection
from worker.config import load_worker_config
from worker.download import download_job, DownloadError, HttpGet, default_http_get

def process_job(job: dict, http_timeout: float, log, *, http_get) -> bool:
    """Download and save one job; log the outcome. Returns True on success.

    Logs the link at INFO before downloading (Req 7.2). On success logs link
    and disk_path (Req 5.2, 7.3). On DownloadError logs at error level with the
    link and cause and returns False (Req 5.1, 7.4). Never raises.
    """

def run_loop(client, config, log, *,
             should_continue: Callable[[], bool] = lambda: True,
             http_get: HttpGet = default_http_get) -> None:
    """Dequeue-download-save until should_continue() is False.

    Each iteration: dequeue(client, queue, dequeue_timeout); None -> log empty
    and continue (Req 2.3); MessageValidationError -> log with cause and
    continue (Req 2.4); a job -> process_job (Req 2.2). A job failure never
    stops the loop (Req 5.3). should_continue is injectable so tests bound the
    loop; in production it is a constant True.
    """

def main(argv: list[str] | None = None) -> int:
    config = load_worker_config(argv)
    log = setup_logging("worker", config.log_level)
    client = create_client(config)
    try:
        validate_connection(client)
    except ConnectionError as e:
        log.error("Redis connection failed: %s", e)
        return 1
    log.info("Redis connection OK; consuming from %s", config.queue_name)
    try:
        run_loop(client, config, log)
    except KeyboardInterrupt:
        log.info("Interrupted; shutting down")
    return 0
```

Notes:
- Startup validation fails fast and returns non-zero before any dequeue (Req 1.2).
- `KeyboardInterrupt` (Ctrl+C) stops the loop cleanly and exits 0 — the operator-facing way to
  stop a long-running worker.
- In production `should_continue` is the default constant `True` (infinite loop). Tests pass a
  bounded predicate (e.g. "stop after N iterations") so the loop terminates deterministically.
- `--help`/invalid flags are handled by argparse in `load_worker_config` (Req 6.4, 6.5).

## Error handling

| Situation | Handling | Requirement |
|---|---|---|
| Redis unreachable at startup | `validate_connection` raises `ConnectionError`; log + exit non-zero, no dequeue | 1.2 |
| Empty-queue timeout (`dequeue` → None) | log "queue empty", continue loop | 2.3 |
| Malformed payload (`dequeue` raises `MessageValidationError`) | log error with cause, continue, no download | 2.4 |
| Non-2xx HTTP status | `DownloadError` with `link` + status; no file written; log error, continue | 3.4, 5.1 |
| Network error / HTTP timeout (`requests.RequestException`) | `DownloadError` with `link` + cause; no file; log error, continue | 3.5, 5.1 |
| Filesystem write error (`OSError`) | `DownloadError` with `disk_path` + cause; log error, continue | 4.5, 5.1 |
| Job succeeds | write file (overwrite, create dirs); log success with `link` + `disk_path` | 4.1-4.4, 5.2 |
| Single job fails | logged at error level; loop continues to next job | 5.1, 5.3 |
| Ctrl+C | `KeyboardInterrupt` caught in `main`; log and exit 0 | lifecycle |
| `--help` / invalid flag | argparse prints usage/error, exits 0 / non-zero | 6.4, 6.5 |

No download retries, re-enqueue, or crash-safety beyond log-and-continue — those are Phase 5.

## Correctness properties

1. **Fetch-then-save only on success:** a file is written at `disk_path` if and only if the HTTP
   fetch returned a 2xx status; a non-2xx status or a request exception writes no file.
   (Req 3.3, 3.4, 3.5, 4.1)
2. **Content integrity:** when a save succeeds, the bytes stored at `disk_path` equal the bytes
   returned by the HTTP layer. (Req 4.4)
3. **Parent directories created:** saving to a `disk_path` whose parent directories do not exist
   creates them before writing. (Req 4.2)
4. **Overwrite:** saving to an existing `disk_path` replaces its contents with the new download.
   (Req 4.3)
5. **Loop resilience:** a single job that fails (bad status, network error, timeout, filesystem
   error, or a malformed message) never terminates the loop; a subsequent valid job is still
   processed. (Req 2.4, 5.1, 5.3)
6. **Download isolation from Redis:** `download_job` depends only on a job dict, a timeout, and
   the injectable HTTP getter — not on the Redis client or the loop. (Req 8.1, 8.2, 8.3)
7. **Fail fast on misconfiguration:** when `validate_connection` fails, `main` returns non-zero
   and never dequeues a job. (Req 1.2)
8. **Timeout applied:** every HTTP GET is issued with the configured `http_timeout`. (Req 3.2)

## Testing strategy

Tests use `pytest`, `fakeredis`, and a mocked HTTP getter; no live Redis, no network (Req 9.1,
9.8). Saves target `tmp_path`. The loop is bounded with an injected `should_continue`.

- **`tests/test_download.py`** (unit, `download_job` / `save_content`)
  - Success: a mocked getter returns a 200 response with known bytes; `download_job` writes those
    bytes to a `tmp_path` `disk_path`, creating missing parent directories; the file content
    equals the mocked content. (Props 1, 2, 3; Req 9.2, 9.3)
  - Overwrite: writing to an existing file replaces its contents. (Prop 4; Req 4.3)
  - Non-2xx status: a mocked 404 raises `DownloadError`; no file is written. (Prop 1; Req 9.4)
  - Network error / timeout: a getter that raises `requests.Timeout` /
    `requests.ConnectionError` raises `DownloadError`; no file is written. (Prop 1; Req 9.5)
  - Filesystem error: a `disk_path` that cannot be written (e.g. parent is a file) raises
    `DownloadError` reporting the `disk_path`. (Req 4.5)
  - Timeout passed through: the mocked getter records that it was called with the configured
    `http_timeout`. (Prop 8; Req 3.2)
- **`tests/test_worker_loop.py`** (loop through `run_loop` / `main`, `fakeredis` + mocked getter)
  - A `fakeredis` queue preloaded with N valid jobs: `run_loop` bounded to N iterations downloads
    and writes all N files under `tmp_path`. (Req 2.2, 9.2)
  - A malformed payload pushed directly onto the list is logged and skipped; a following valid
    job is still processed. (Prop 5; Req 2.4, 9.6)
  - One job whose getter fails (bad status or exception) is logged and skipped; a following valid
    job is still processed. (Prop 5; Req 5.3, 9.7)
  - `main` with a client factory patched to a failing `validate_connection` returns non-zero and
    performs no dequeue. (Prop 7; Req 1.2)
  - Empty queue: `dequeue` returns `None`; the bounded loop logs empty and exits without writing.
    (Req 2.3)

Tests inject the Redis client / client factory, the HTTP getter, and the `should_continue`
predicate so no real server, network, or infinite loop is involved.

## Design decisions and rationale

- **Download logic lives in its own module.** `worker/download.py` has no Redis knowledge and
  takes an injectable `http_get`, so the HTTP + disk behavior is unit-testable offline and the
  consumption loop stays thin. This directly satisfies Req 8 and keeps the defense simple.
- **Binary write, verbatim content.** Writing `response.content` (bytes) rather than decoded
  text avoids re-encoding surprises and guarantees the stored file equals what was downloaded
  (Prop 2). HTML pages are saved exactly as served.
- **Status check instead of `raise_for_status`.** Checking `200 <= status <= 299` explicitly lets
  the worker treat redirects and any non-2xx uniformly as "not a page to save" and report the
  status code, matching Req 3.4 wording.
- **Injectable stop condition for the loop.** A production worker loops forever; tests need
  termination. A `should_continue` predicate (default constant `True`) makes the loop bounded in
  tests without a separate code path, keeping test and production behavior identical except for
  the stop signal.
- **`WorkerConfig` extends `Config`, reuses the shared parser.** Mirrors how Phase 3 extended the
  master parser. The shared `common.config` and its env/default precedence are untouched; Phase 4
  only adds `--http-timeout`. `create_client` works unchanged because `WorkerConfig` is a
  `Config`.
- **Skip-and-log, not fail-fast, per job.** One unreachable page must not stop the worker from
  draining the rest of the queue; this matches the steering's "avoid message loss / handle
  failures explicitly" intent. Startup connection validation still fails fast for the
  misconfiguration case. Download retries and re-enqueue are deliberately deferred to Phase 5.
- **Ctrl+C is a clean stop.** Catching `KeyboardInterrupt` in `main` gives the operator a tidy
  way to shut a long-running worker down with exit 0, instead of a traceback.
