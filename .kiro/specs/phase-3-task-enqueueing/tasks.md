# Implementation Plan — Phase 3: Task Enqueueing by Master

## Overview

These tasks implement the enqueue step described in `design.md`: after the Phase 2 crawl
produces task messages, the master validates the Redis connection, pushes each task with
`LPUSH`, retries transient failures with exponential backoff, logs every outcome, and prints a
per-run summary. A `--no-enqueue` flag skips the push for debugging.

Build order: the retry helper and batch enqueue in `master/enqueue.py` first (with its data
models), then its unit tests, then the config extension (connection fields + enqueue flags),
then wiring the enqueue step into `master/__main__.py`, then end-to-end tests, then a final
verification. All tests use `fakeredis` and an injected no-op `sleep`, so the suite stays
offline and fast.

## Tasks

- [x] 1. Implement the retry helper and batch enqueue in `master/enqueue.py`
  - Define `RetryPolicy(max_attempts: int, base_delay: float)` (frozen) and `EnqueueReport(enqueued=0, failed=0, retried=0)` with `total` and `all_ok` properties; define `EnqueueError(Exception)`.
  - Implement `with_retry(operation, policy, *, sleep=time.sleep, retry_on=(redis.RedisError,))` returning `(result, attempts_used)`; retry only on `retry_on`; sleep `base_delay * 2**(k-1)` before the k-th retry; no sleep after the final attempt; raise `EnqueueError` (chaining the last cause) when all attempts fail; with `max_attempts == 1`, call once and never sleep.
  - Implement `enqueue_tasks(client, queue_name, tasks, policy, log, *, sleep=time.sleep)`: for each task run `with_retry(lambda: enqueue(client, queue_name, task), policy, sleep=sleep)`; on success increment `enqueued` (and `retried` when `attempts_used > 1`) and log; on `EnqueueError` increment `failed`, log an error with `task["link"]` and the cause, and continue; return the `EnqueueReport`.
  - _Requirements: 2.1, 2.2, 3.1, 3.2, 3.3, 3.5, 4.1, 4.2, 7.2, 7.3_

- [x] 2. Write enqueue unit tests in `tests/test_enqueue.py` using `fakeredis`
  - `with_retry`: first-try success returns `(result, 1)` and never sleeps; success on the 3rd attempt after two transient errors records injected sleep delays `[base, 2*base]`; all-fail raises `EnqueueError` after exactly `max_attempts`; `max_attempts == 1` calls once with no sleep.
  - `enqueue_tasks`: pushes all tasks to a `fakeredis` client and dequeuing returns valid Phase 1 messages in FIFO order; a task that fails transiently N−1 times is counted `retried` and `enqueued`; a task that always fails is counted `failed`, the rest still enqueue, and `report.all_ok` is False.
  - Inject a no-op `sleep`; run with `pytest`; no network, no live Redis.
  - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.7, 3.2, 3.3, 3.5, 4.2_

- [x] 3. Extend `master/config.py` with connection fields and enqueue flags
  - Add `redis_host`, `redis_port`, `queue_name` to `CrawlerConfig` (read from the already-parsed inherited flags) so `common.queue.create_client(config)` works unchanged.
  - Add `no_enqueue: bool`, `enqueue_retries: int`, `retry_backoff: float` to `CrawlerConfig`; add flags `--no-enqueue` (`store_true`), `--enqueue-retries` (`type=int`, default 3), `--retry-backoff` (`type=float`, default 0.5) with defaults `DEFAULT_ENQUEUE_RETRIES=3`, `DEFAULT_RETRY_BACKOFF=0.5`.
  - Implement `retry_policy_of(config) -> RetryPolicy` building a policy from the two retry fields.
  - Keep all Phase 2 fields, flags, and error behavior unchanged.
  - _Requirements: 3.4, 5.1, 6.1, 6.2_

- [x] 4. Wire the enqueue step into `master/__main__.py`
  - After `run_crawl` and the crawl summary: when `--no-enqueue`, log that enqueue is skipped and return the Phase 2 exit code (no Redis contact); when there are zero tasks, log "Nothing to enqueue" and return the crawl-based code.
  - Otherwise `create_client(config)` → `validate_connection` (log error and return non-zero on failure, before any push) → `enqueue_tasks(client, config.queue_name, result.tasks, retry_policy_of(config), log)`.
  - Log an enqueue summary with counts enqueued/failed (and retried); return 0 only when the crawl had ≥1 success and `report.all_ok`, else non-zero.
  - _Requirements: 1.1, 1.2, 1.3, 2.3, 2.4, 4.3, 4.4, 5.2, 5.3, 7.1, 7.4_

- [x] 5. Write end-to-end master enqueue tests in `tests/test_master_enqueue.py`
  - Patch/inject the Redis client factory so `main` uses a `fakeredis` client (or a failing fake); use the `tests/fixtures/romania.html` local source.
  - Assert `main([... --no-enqueue])` performs no Redis operations and exits on the crawl rule; `main([...])` with a working fake client enqueues 20 tasks and exits 0; `main([...])` with a persistently failing client exits non-zero.
  - Run with `pytest`; no network, no live Redis.
  - _Requirements: 5.2, 5.3, 2.1, 4.3, 8.6, 8.7_

- [x] 6. Verify the full Phase 3 functional output
  - Run `pytest` and confirm all Phase 1–3 tests pass with no live Redis and no network.
  - Confirm `python -m master --help` lists the enqueue flags (`--no-enqueue`, `--enqueue-retries`, `--retry-backoff`) and the inherited connection flags, and exits 0; an invalid flag exits non-zero.
  - Confirm `python -m master --source local --local-dir tests/fixtures --country romania --no-enqueue` logs the crawl summary, skips enqueue, and makes no Redis connection.
  - _Requirements: 8.7, 6.3, 6.4, 5.2_

## Task Dependency Graph

```
1 (enqueue.py) ──┬─▶ 2 (enqueue unit tests)
                 └─▶ 4 (__main__ wiring)

3 (config ext) ──▶ 4 (__main__ wiring)

4 (__main__) ──▶ 5 (e2e tests) ──▶ 6 (verify)
```

Dependencies:
- **1** (enqueue helper + models) depends on `common/queue.py` (existing).
- **2** (unit tests) depends on **1**.
- **3** (config extension) depends on `master/config.py` and `master/enqueue.py` (for `RetryPolicy` in `retry_policy_of`), i.e. on **1**.
- **4** (`__main__` wiring) depends on **1** and **3**.
- **5** (end-to-end tests) depends on **4** and the fixture.
- **6** (verification) depends on **4** and **5**.

```json
{
  "tasks": {
    "1": { "dependsOn": [] },
    "2": { "dependsOn": ["1"] },
    "3": { "dependsOn": ["1"] },
    "4": { "dependsOn": ["1", "3"] },
    "5": { "dependsOn": ["4"] },
    "6": { "dependsOn": ["4", "5"] }
  },
  "waves": [
    { "id": 0, "tasks": ["1"] },
    { "id": 1, "tasks": ["2", "3"] },
    { "id": 2, "tasks": ["4"] },
    { "id": 3, "tasks": ["5"] },
    { "id": 4, "tasks": ["6"] }
  ]
}
```

## Notes

- **Reuses Phase 1/2:** no new queue or message code; `common.queue.enqueue` (serialize + LPUSH),
  `create_client`, and `validate_connection` are used as-is. The crawler and its output are
  unchanged.
- **Offline, fast tests:** all tests use `fakeredis` and an injected no-op `sleep`, so retries
  add no real delay and no server is needed. The `tests/fixtures/romania.html` fixture backs the
  end-to-end master test.
- **Config extension is additive:** task 3 only adds fields/flags to `CrawlerConfig`; existing
  Phase 2 fields, flags, and `parser.error` behavior stay the same, so Phase 2 tests keep passing.
- **Confirmed decisions:** integrated crawl→enqueue run; `--no-enqueue` dry-run flag; exponential
  backoff with defaults 3 attempts / 0.5s base; connection fields added to `CrawlerConfig`.
