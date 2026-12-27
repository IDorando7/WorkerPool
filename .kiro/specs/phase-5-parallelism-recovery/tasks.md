# Implementation Plan — Phase 5: Parallelism, Scaling & Failure Recovery

## Overview

These tasks implement the reliable, scalable worker described in `design.md`, built on the Phase 4
worker without changing the master, the message format, or the existing `enqueue`/`dequeue`
contract. Three concerns are added in small, testable units: a retry-with-backoff driver
(`worker/retry.py`), reliable claim/acknowledge queue helpers (additive in `common/queue.py`), and
startup recovery plus competing-consumer wiring in `worker/__main__.py`, with the three new config
flags in `worker/config.py`.

Build order: the retry driver and the reliable-queue helpers first (independent), each with its
tests; then the config extension; then the `__main__` rewrite that composes claim → retry → save →
acknowledge with startup recovery; then loop/recovery/parallel tests; then a final verification.

All tests are offline: `fakeredis` for Redis, `unittest.mock` for the HTTP layer, and an injected
`sleep` recorder so no real backoff delay is incurred. Property tests use **Hypothesis** (added to
`requirements-dev.txt`) with at least 100 examples each, mapped one-to-one to the design's
correctness properties.

## Tasks

- [x] 1. Add Hypothesis to dev dependencies
  - Add `hypothesis` to `requirements-dev.txt` (alongside `pytest` and `fakeredis`).
  - Confirm it imports in the project venv (`python -c "import hypothesis"`).
  - _Requirements: 10.1_

- [x] 2. Implement the retry driver in `worker/retry.py`
  - Define `RetryPolicy(max_attempts: int, base_delay: float)` (frozen; `max_attempts >= 1`).
  - Implement `download_with_retry(job, http_timeout, policy, *, http_get=default_http_get, sleep=time.sleep, log=None) -> DownloadResult`: call `download_job` up to `policy.max_attempts` times; return the `DownloadResult` on the first success; on `DownloadError` retry, sleeping `policy.base_delay * 2**(k-1)` before retry `k` (k starting at 1) and never after the final attempt; if every attempt fails, re-raise the last `DownloadError`.
  - When `max_attempts == 1`, call `download_job` exactly once with no sleep.
  - Log each retry with the `link` and the attempt number when `log` is provided.
  - Import `download_job`, `DownloadError`, `DownloadResult`, `HttpGet`, `default_http_get` from `worker.download`; import nothing from `master`.
  - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 2.4, 9.2_

- [x] 3. Write retry property and example tests in `tests/test_retry.py`
  - [x] 3.1 Property: attempt count is bounded and exact (maps to design Property 1)
    - With Hypothesis over `max_attempts >= 1` and a download that succeeds on attempt `s` or never, assert `download_job` is called exactly `min(s, max_attempts)` times; on success it returns, otherwise it raises the last `DownloadError`.
    - Use a fake `http_get`/stub `download_job` counter; `sleep` is a no-op recorder; >= 100 examples.
    - _Requirements: 1.1, 1.3, 1.4, 2.4, 10.1_
  - [x] 3.2 Property: backoff sequence and count are deterministic (maps to design Property 2)
    - With Hypothesis over `max_attempts >= 1`, `base_delay >= 0`, and a failure count `f`, assert the recorded sleep delays equal `[base_delay * 2**(k-1) for k in 1..(attempts_used-1)]`: one fewer sleep than attempts, geometric, none after the final attempt.
    - _Requirements: 1.2, 1.5, 2.4, 10.1_
  - [x] 3.3 Example: fail-then-succeed and always-fail
    - Fail once then succeed within the limit → one saved result and exactly two attempts; always-fail → exactly `max_attempts` attempts, last `DownloadError` re-raised, no file written (mock save/getter).
    - Assert a retry is logged with the `link` and attempt number (`caplog`).
    - _Requirements: 1.1, 1.4, 9.2, 10.2, 10.3_

- [x] 4. Add reliable-queue helpers to `common/queue.py`
  - Implement `claim(client, queue_name, inprogress_name, timeout=5) -> str | None`: `BRPOPLPUSH` source tail → in-progress head, blocking up to `timeout`; return the raw JSON payload string moved, or `None` on an empty-queue timeout. Do not parse here.
  - Implement `acknowledge(client, inprogress_name, payload) -> int`: `LREM(inprogress_name, 1, payload)`; return the removed count.
  - Implement `peek_inprogress(client, inprogress_name) -> list[str]`: `LRANGE(inprogress_name, 0, -1)`.
  - Keep existing `enqueue`/`dequeue`/`create_client`/`validate_connection` unchanged; payloads stay `str` (`decode_responses=True`).
  - _Requirements: 3.1, 3.2, 3.3, 4.1, 4.2_

- [x] 5. Write reliable-queue property and example tests in `tests/test_reliable_queue.py`
  - [x] 5.1 Property: claim then acknowledge is a round trip to empty (maps to design Property 3)
    - With Hypothesis over valid jobs and extra queued payloads, assert that after `claim` + `acknowledge` the in-progress list is empty and the rest of the main queue is unchanged; >= 100 examples on `fake_client`.
    - _Requirements: 3.1, 4.1, 10.4_
  - [x] 5.2 Property: an unacknowledged claim is never lost (maps to design Property 4)
    - With Hypothesis over valid jobs, assert that after `claim` with no `acknowledge`, the payload is still on the in-progress list (`peek_inprogress`); >= 100 examples.
    - _Requirements: 4.3, 4.4, 10.6_
  - [x] 5.3 Example: claim timeout and FIFO order
    - `claim` on an empty queue returns `None` and leaves the in-progress list unchanged; claim order matches `enqueue` (FIFO) order for a few preloaded jobs.
    - _Requirements: 3.1, 3.3_

- [x] 6. Extend `worker/config.py` with retry and worker-id flags
  - Add `DEFAULT_MAX_ATTEMPTS = 3`, `DEFAULT_RETRY_BASE_DELAY = 0.5`; extend `WorkerConfig` with `max_attempts: int`, `retry_base_delay: float`, `worker_id: str`.
  - In `load_worker_config`, add `--max-attempts` (`MAX_ATTEMPTS` env), `--retry-base-delay` (`RETRY_BASE_DELAY` env), and `--worker-id` (`WORKER_ID` env, default `f"{socket.gethostname()}:{os.getpid()}"`), keeping precedence CLI > env > default.
  - Provide `inprogress_name(config) -> str` returning `f"{config.queue_name}:inprogress:{config.worker_id}"`.
  - Keep the shared parser and the Phase 4 flags unchanged.
  - _Requirements: 2.1, 2.2, 2.3, 7.4, 8.4_

- [x] 7. Write config tests in `tests/test_worker_config.py`
  - Assert defaults, env defaults, and CLI-beats-env precedence for `--max-attempts`, `--retry-base-delay`, and `--worker-id`.
  - Assert the default `worker_id` is non-empty and that distinct worker ids yield distinct `inprogress_name` values (isolation).
  - _Requirements: 2.1, 2.2, 2.3, 7.2, 7.4, 10.1_

- [x] 8. Rewrite the worker loop with reliable claim, retry, recovery in `worker/__main__.py`
  - `process_claimed(payload, config, log, *, http_get, sleep) -> bool`: parse with `common.messages.parse_message`; on `MessageValidationError` log the cause and return `False` (no download); otherwise call `download_with_retry` with the config's `RetryPolicy`; on success log saved (`link` + `disk_path`); on exhausted `DownloadError` log permanent failure (`link` + last cause); never raise.
  - `handle_claim(client, payload, config, log, *, http_get, sleep)`: call `process_claimed` then always `acknowledge(client, inprogress_name(config), payload)` in a `finally`, so saved, permanently-failed, and malformed all remove the job once.
  - `recover_inprogress(client, config, log, *, http_get, sleep)`: for each payload from `peek_inprogress(client, inprogress_name(config))`, log recovery with the `link` (or malformed) and run `handle_claim`; runs before the main loop.
  - `run_loop(client, config, log, *, should_continue=lambda: True, http_get=default_http_get, sleep=time.sleep)`: while `should_continue()`, `claim(client, config.queue_name, inprogress_name(config), config.dequeue_timeout)`; `None` → log empty and continue; a payload → `handle_claim`; a single job's failure never stops the loop.
  - `main(argv=None) -> int`: `load_worker_config` → `setup_logging("worker", ...)` → `create_client` → `validate_connection` (log + return 1 on failure, before any claim) → `recover_inprogress` → `run_loop`; catch `KeyboardInterrupt`, log, return 0.
  - _Requirements: 3.1, 3.2, 3.3, 4.1, 4.2, 4.3, 4.4, 5.1, 5.2, 5.3, 5.4, 6.1, 6.2, 6.3, 7.1, 7.3, 8.1, 8.2, 8.3, 8.4, 8.5, 9.1, 9.3, 9.4_

- [x] 9. Write loop, recovery, and malformed tests in `tests/test_worker_loop_phase5.py`
  - [x] 9.1 Property: malformed payloads are always acknowledged (maps to design Property 5)
    - With Hypothesis over payloads that fail `parse_message`, preload one on the in-progress list, run `handle_claim`, and assert the in-progress list ends empty and no download is attempted; >= 100 examples.
    - _Requirements: 6.1, 6.2, 10.7_
  - [x] 9.2 Startup recovery ordering and acknowledge
    - Preload a valid job on the in-progress list and a different job on the main queue; run `recover_inprogress` then one bounded `run_loop` step; assert the recovered job is processed first, its file written, and both lists end empty.
    - Empty in-progress list → `recover_inprogress` does nothing and claims proceed.
    - Assert recovery is logged with the `link` (`caplog`).
    - _Requirements: 5.1, 5.2, 5.4, 9.3, 10.5_
  - [x] 9.3 Crash-then-recover and per-job isolation
    - Simulate a crash: `claim` a job but do not acknowledge (skip `handle_claim`); assert it stays on the in-progress list, then a fresh `recover_inprogress` processes it and leaves the list empty (no loss).
    - A failing job (exhausts retries) is acknowledged and logged; a following valid job on the queue is still processed.
    - Malformed claimed payload → logged, not downloaded, removed; following valid job still processed.
    - _Requirements: 4.4, 5.3, 6.3, 8.3, 9.4, 10.6_
  - [x] 9.4 Connection failure exits non-zero before any claim
    - Patch `create_client` so `validate_connection` fails; assert `main(...)` returns non-zero and no claim/`BRPOPLPUSH` occurs.
    - _Requirements: 8.1_

- [x] 10. Write the parallel competing-consumers test in `tests/test_parallel_workers.py`
  - [x] 10.1 Property: exactly-once delivery across two workers (maps to design Property 6)
    - With Hypothesis over a set of distinct valid jobs preloaded on one shared `fake_client` main queue, drain it with two workers with distinct worker ids (bounded loops, mocked getter, no-op sleep); assert the multiset of jobs reaching a terminal outcome across both workers equals the input set exactly — each once, none duplicated, none lost — and both in-progress lists end empty; >= 100 examples.
    - _Requirements: 7.1, 7.2, 7.3, 10.8_

- [x] 11. Verify the full Phase 5 functional output
  - Run `pytest` and confirm all Phase 1–5 tests pass offline (no live Redis, no network, no real backoff delay).
  - Confirm `python -m worker --help` lists the new `--max-attempts`, `--retry-base-delay`, and `--worker-id` flags plus the inherited Phase 4 flags, and exits 0; an invalid flag exits non-zero.
  - Confirm with no Redis running `python -m worker` fails fast (logs a connection error, exits non-zero) before any claim.
  - _Requirements: 8.5, 8.1, 10.9_

- [~] 12. Optional: live multi-worker reliability demo
  - With a local/Docker Redis, enqueue a batch including a URL that fails, run two `python -m worker` processes, and observe retries, each job handled once, and files written to disk.
  - Interrupt one worker mid-run and confirm its claimed job is recovered on restart (no loss).
  - _Requirements: 1.1, 4.4, 5.1, 7.1_

## Task Dependency Graph

```
1 (hypothesis dep) ──▶ 3.1 3.2 3.3, 5.1 5.2 5.3, 9.1 9.2 9.3 9.4, 10.1 (property/offline tests)

2 (worker/retry.py) ──┬─▶ 3.1 3.2 3.3 (retry tests)
                      └─▶ 8 (__main__)

4 (queue helpers) ──┬─▶ 5.1 5.2 5.3 (queue tests)
                    └─▶ 8 (__main__)

6 (worker/config) ──┬─▶ 7 (config tests)
                    └─▶ 8 (__main__)

8 (__main__) ──┬─▶ 9.1 9.2 9.3 9.4 (loop/recovery tests)
               ├─▶ 10.1 (parallel test)
               └─▶ 11 (verify)

9.*, 10.1 ──▶ 11 (verify) ──▶ 12 (optional live demo)
```

Dependencies (leaf tasks only; parents 3, 5, 9, 10 are represented by their subtasks):
- **1** (Hypothesis dependency) has no code dependency; the property/offline test subtasks need it.
- **2** (retry driver) depends on `worker/download.py` (existing); independent of **4** and **6**.
- **3.1–3.3** (retry tests) depend on **2** and **1**.
- **4** (reliable-queue helpers) depends on `common/queue.py` (existing); independent of **2** and **6**.
- **5.1–5.3** (queue tests) depend on **4** and **1**.
- **6** (worker config) depends on `worker/config.py` (existing); independent of **2** and **4**.
- **7** (config tests) depends on **6**.
- **8** (`__main__` rewrite) depends on **2**, **4**, and **6**.
- **9.1–9.4** (loop/recovery tests) depend on **8** and **1**.
- **10.1** (parallel test) depends on **8** and **1**.
- **11** (verification) depends on **8** and every test subtask (**9.1–9.4**, **10.1**).
- **12** (optional live demo) depends on **11**.

```json
{
  "tasks": {
    "1": { "dependsOn": [] },
    "2": { "dependsOn": [] },
    "3.1": { "dependsOn": ["1", "2"] },
    "3.2": { "dependsOn": ["1", "2"] },
    "3.3": { "dependsOn": ["1", "2"] },
    "4": { "dependsOn": [] },
    "5.1": { "dependsOn": ["1", "4"] },
    "5.2": { "dependsOn": ["1", "4"] },
    "5.3": { "dependsOn": ["1", "4"] },
    "6": { "dependsOn": [] },
    "7": { "dependsOn": ["6"] },
    "8": { "dependsOn": ["2", "4", "6"] },
    "9.1": { "dependsOn": ["1", "8"] },
    "9.2": { "dependsOn": ["1", "8"] },
    "9.3": { "dependsOn": ["1", "8"] },
    "9.4": { "dependsOn": ["8"] },
    "10.1": { "dependsOn": ["1", "8"] },
    "11": { "dependsOn": ["8", "9.1", "9.2", "9.3", "9.4", "10.1"] },
    "12": { "dependsOn": ["11"] }
  },
  "waves": [
    { "id": 0, "tasks": ["1", "2", "4", "6"] },
    { "id": 1, "tasks": ["3.1", "3.2", "3.3", "5.1", "5.2", "5.3", "7", "8"] },
    { "id": 2, "tasks": ["9.1", "9.2", "9.3", "9.4", "10.1"] },
    { "id": 3, "tasks": ["11"] },
    { "id": 4, "tasks": ["12"] }
  ]
}
```

## Notes

- **Reuses earlier phases:** `worker/download.py` (`download_job`, `DownloadError`, `save_content`),
  `common/messages` (`parse_message`, `MessageValidationError`), `common/logging_setup`,
  `common/config` and the Phase 4 `worker/config.py` flags are all reused; `common/queue.py` gains
  only additive helpers and keeps `enqueue`/`dequeue` unchanged. The retry driver mirrors Phase 3's
  `master/enqueue.py` but imports nothing from `master`.
- **Reliable queue:** `claim` (`BRPOPLPUSH`) + `acknowledge` (`LREM`) with a per-worker in-progress
  list means a job lives in Redis until a terminal outcome; `acknowledge` runs in a `finally`, so a
  process crash mid-download skips it and the job is recovered on the worker's next startup.
- **Offline, fast, terminating tests:** `fakeredis`, a mocked HTTP getter, bounded `should_continue`
  loops, and an injected `sleep` recorder — no server, no network, no real delay, no infinite loop.
- **Property tests map 1:1 to design properties:** 3.1→P1, 3.2→P2, 5.1→P3, 5.2→P4, 9.1→P5, 10.1→P6,
  each with Hypothesis and >= 100 examples.
- **Confirmed decisions:** retry all `DownloadError`s with exponential backoff (default 3 attempts,
  base 0.5s); reliable `BRPOPLPUSH` claim with per-worker in-progress list; recover only this
  worker's own list; parallelism via multiple `python -m worker` processes (no launcher);
  Hypothesis for property-based testing. Summaries/monitoring are deferred to Phase 6.
```
