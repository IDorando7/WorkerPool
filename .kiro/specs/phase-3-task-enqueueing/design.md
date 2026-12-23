# Design Document — Phase 3: Task Enqueueing by Master

## Overview

Phase 3 connects the Phase 2 crawler to the Phase 1 queue. After `run_crawl` produces a
`CrawlResult` whose `tasks` are valid Phase 1 messages, the master validates the Redis
connection, pushes each task with `LPUSH`, retries transient failures with exponential
backoff, logs every outcome, and prints a per-run enqueue summary. Enqueueing is integrated
into the single `python -m master` run, with a `--no-enqueue` flag to skip it for debugging.

The design adds one small module, `master/enqueue.py`, holding a pure retry helper and an
enqueue-the-batch function. The entry point `master/__main__.py` gains an enqueue step after
the existing crawl. No new third-party dependency: it reuses `common/queue.py`
(`create_client`, `validate_connection`, `enqueue`) and the `redis` client already in use.

### Design principles
- **Reuse Phase 1 and Phase 2:** no new queue or message code; the crawler output feeds
  `common.queue.enqueue` unchanged.
- **One place for retry:** a single `with_retry` helper owns the attempt/backoff loop so it is
  trivially testable and reused per task.
- **Skip and continue:** a task that exhausts its attempts is logged and counted, never
  aborting the batch — matching Phase 2's per-country isolation.
- **Fail fast on misconfiguration:** validate the connection once up front; a dead Redis exits
  non-zero before any task is attempted.
- **Debuggable:** `--no-enqueue` runs the crawl and summary with zero Redis contact.
- **Functions over frameworks:** plain functions and a small result dataclass, consistent with
  Phases 1–2.

## Architecture

```
            python -m master (crawl + enqueue in one run)
                                │
                                ▼
                  load_crawler_config()  ── + enqueue flags ──▶ CrawlerConfig
                                │
                                ▼
                      run_crawl() ─────────▶ CrawlResult.tasks  (Phase 1 messages)
                                │
                      --no-enqueue? ──yes──▶ log summary, exit on crawl rule
                                │ no
                                ▼
                 create_client(config) → validate_connection()
                                │   (fail fast: log + exit non-zero on failure)
                                ▼
                     enqueue_tasks(client, queue, tasks, policy, log)
                                │  per task: with_retry(enqueue, policy)
                     ┌──────────┴───────────┐
                     ▼                      ▼
             success (maybe             persistent failure
             after retries)             (log error, count failed)
                     └──────────┬───────────┘
                                ▼
                         EnqueueReport(enqueued, failed)
                                │
                                ▼
                 log "Enqueue summary: N enqueued, M failed"
                 exit non-zero if M > 0 (or crawl had no success)
```

Data flow:
1. `load_crawler_config` now also parses `--no-enqueue`, `--enqueue-retries`, `--retry-backoff`.
2. `run_crawl` returns `CrawlResult` exactly as in Phase 2.
3. If `--no-enqueue`, log the crawl summary and return the Phase 2 exit code (no Redis contact).
4. Otherwise build the client and `validate_connection`; on failure log and return non-zero.
5. `enqueue_tasks` pushes each task via `with_retry(lambda: enqueue(...), policy)`.
6. Log the enqueue summary; combine the crawl and enqueue outcomes into the exit code.

## Data Models

New types live in `master/enqueue.py`. They are plain dataclasses consistent with Phases 1–2.

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int    # total tries per task; 1 = no retry. Default 3.
    base_delay: float    # seconds; delay before retry k is base_delay * 2**(k-1). Default 0.5.

@dataclass
class EnqueueReport:
    enqueued: int = 0        # tasks pushed successfully (with or without retries)
    failed: int = 0          # tasks that failed every attempt
    retried: int = 0         # tasks that succeeded only after >=1 retry (for logging/summary)

    @property
    def total(self) -> int: ...   # enqueued + failed
    @property
    def all_ok(self) -> bool: ... # failed == 0
```

| Model | Fields | Produced by | Consumed by |
|---|---|---|---|
| `RetryPolicy` | `max_attempts: int`, `base_delay: float` | `load_crawler_config` (from flags) | `with_retry`, `enqueue_tasks` |
| `EnqueueReport` | `enqueued`, `failed`, `retried` | `enqueue_tasks` | `__main__` summary + exit code |
| Task message | `{"link": str, "disk_path": str}` | Phase 2 `run_crawl` | `common.queue.enqueue` |

The task message is unchanged (Phase 1 contract). Phase 3 never mutates it; it serializes and
pushes it via `common.queue.enqueue`, which already calls `serialize` + `LPUSH`.

## Components and interfaces

### `master/enqueue.py` — retry helper and batch enqueue

```python
import logging, time
from typing import Callable, TypeVar
import redis
from common.queue import enqueue
from master.enqueue import RetryPolicy, EnqueueReport   # defined in this module

T = TypeVar("T")

class EnqueueError(Exception):
    """Raised by with_retry when all attempts fail; carries the last cause."""

def with_retry(
    operation: Callable[[], T],
    policy: RetryPolicy,
    *,
    sleep: Callable[[float], None] = time.sleep,
    retry_on: tuple[type[BaseException], ...] = (redis.RedisError,),
) -> tuple[T, int]:
    """Call operation(), retrying on retry_on up to policy.max_attempts.

    Returns (result, attempts_used). Waits policy.base_delay * 2**(k-1) before
    the k-th retry (k starting at 1) using sleep. Re-raises the last error
    wrapped in EnqueueError when every attempt fails. `sleep` is injectable so
    tests run with no real delay.
    """

def enqueue_tasks(
    client: redis.Redis,
    queue_name: str,
    tasks: list[dict],
    policy: RetryPolicy,
    log: logging.Logger,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> EnqueueReport:
    """Enqueue every task with per-task retry, skip-and-log on persistent failure.

    For each task: with_retry(lambda: enqueue(client, queue_name, task), policy).
    On success, increment enqueued (and retried when attempts_used > 1) and log.
    On EnqueueError, increment failed, log an error with task['link'] and the
    cause, and continue. Returns the EnqueueReport.
    """
```

Behavior details:
- **Attempt counting (Req 3.1, 3.5):** `max_attempts` is the total number of tries. With
  `max_attempts == 1` the operation is called once and any error propagates immediately with no
  sleep. With `max_attempts == 3`, up to two retries follow the first try.
- **Backoff (Req 3.2):** before the k-th retry the helper sleeps `base_delay * 2**(k-1)` — so
  `base_delay`, then `2*base_delay`, etc. No sleep after the final attempt.
- **Transient classification (Req 3.1):** only `redis.RedisError` (and subclasses) is retried;
  other exceptions propagate (they are bugs, not transient I/O). `retry_on` is parameterized so
  tests can inject their own transient type.
- **Retried success (Req 3.3):** when `attempts_used > 1`, log at INFO that the task succeeded
  after N attempts and count it in `retried`.
- **Persistent failure (Req 4.1, 4.2):** `with_retry` raises `EnqueueError`; `enqueue_tasks`
  catches it, logs `error` with the task's `link` and cause, increments `failed`, and continues.
- **Injectable `sleep`:** defaults to `time.sleep`; tests pass a no-op so the suite is fast.

### `master/config.py` — enqueue flags (extended)

Add three flags to the existing crawler parser (keeping all Phase 2 flags and the inherited
Phase 1 connection flags):

```python
DEFAULT_ENQUEUE_RETRIES = 3     # total attempts per task
DEFAULT_RETRY_BACKOFF = 0.5     # base delay seconds

@dataclass(frozen=True)
class CrawlerConfig:
    # ... existing Phase 2 fields ...
    no_enqueue: bool            # --no-enqueue (default False)
    enqueue_retries: int        # --enqueue-retries (default 3)
    retry_backoff: float        # --retry-backoff (default 0.5)
```

- `--no-enqueue` (`action="store_true"`): crawl-only / dry run (Req 5).
- `--enqueue-retries` (`type=int`, default 3): total attempts per task (Req 3.4, 6.2).
- `--retry-backoff` (`type=float`, default 0.5): base backoff seconds (Req 3.4, 6.2).
- The inherited `--redis-host`, `--redis-port`, `--queue-name` (Phase 1) supply the connection
  and queue (Req 6.1). A helper `retry_policy_of(config) -> RetryPolicy` builds the policy from
  the two retry fields.

### `master/__main__.py` — crawl then enqueue (extended)

```python
def main(argv=None) -> int:
    config = load_crawler_config(argv)
    log = setup_logging("master", config.log_level)
    source = make_source(config)
    result = run_crawl(config, source, log)
    log.info("Crawl summary: %d succeeded, %d failed, %d tasks",
             result.succeeded, result.failed, len(result.tasks))
    crawl_ok = result.succeeded > 0

    if config.no_enqueue:
        log.info("Skipping enqueue (--no-enqueue); %d tasks not pushed", len(result.tasks))
        return 0 if crawl_ok else 1

    if not result.tasks:
        log.info("Nothing to enqueue")
        return 0 if crawl_ok else 1

    client = create_client(config)                 # host/port from inherited flags
    try:
        validate_connection(client)
    except ConnectionError as e:
        log.error("Redis connection failed: %s", e)
        return 1
    log.info("Redis connection OK; enqueueing %d tasks", len(result.tasks))

    report = enqueue_tasks(client, config.queue_name, result.tasks,
                           retry_policy_of(config), log)
    log.info("Enqueue summary: %d enqueued, %d failed (%d needed retries)",
             report.enqueued, report.failed, report.retried)

    return 0 if (crawl_ok and report.all_ok) else 1
```

Notes:
- `create_client`/`validate_connection` come from `common.queue`; `create_client` needs a
  config with `redis_host`/`redis_port`/`queue_name`. `CrawlerConfig` already carries
  `queue_name`? It does not in Phase 2 — see **Design decisions** below for how the connection
  fields are obtained.
- Exit code combines crawl and enqueue (Req 4.3, 4.4): non-zero if the crawl produced no
  success or any task failed to enqueue.
- `--help`/invalid flags are handled by argparse in `load_crawler_config` (Req 6.3, 6.4).

## Error handling

| Situation | Handling | Requirement |
|---|---|---|
| Redis unreachable at startup (enqueue mode) | `validate_connection` raises `ConnectionError`; log + exit non-zero, no tasks attempted | 1.2 |
| Transient `redis.RedisError` on a push | `with_retry` retries up to `max_attempts` with exponential backoff | 3.1, 3.2 |
| Task succeeds after retries | counted as enqueued + retried; logged at INFO | 3.3 |
| Task fails every attempt | `EnqueueError`; `enqueue_tasks` logs error w/ `link`, counts failed, continues | 4.1, 4.2 |
| Any task failed persistently | exit non-zero after all tasks attempted | 4.3 |
| Zero tasks produced | log "Nothing to enqueue", no Redis push | 2.4 |
| `--no-enqueue` set | crawl + summary only; no client, no PING, no push | 5.2, 5.3 |
| `--help` / invalid flag | argparse prints usage/error, exits 0 / non-zero | 6.3, 6.4 |
| `max_attempts == 1` | single try, no retry, no sleep | 3.5 |

No dead-letter queue or ack/visibility handling (deferred). Non-`RedisError` exceptions are not
retried and propagate as programming errors.

## Correctness properties

1. **All-or-logged:** after `enqueue_tasks`, `report.enqueued + report.failed == len(tasks)`;
   every task is either on the queue or counted as failed and logged. (Req 2.1, 4.2)
2. **FIFO preserved:** tasks are enqueued in crawler order, so dequeue returns them in that same
   order (Phase 1 `LPUSH`/`BRPOP` FIFO). (Req 2.2, 8.3)
3. **Message integrity:** each enqueued payload parses back to a valid Phase 1 message with the
   original `link` and `disk_path`. (Req 2.3, 8.2)
4. **Attempt bound:** `with_retry` calls `operation` at most `policy.max_attempts` times and, on
   total failure, raises after exactly that many attempts; `attempts_used` is in
   `1..max_attempts`. (Req 3.1, 3.5)
5. **Backoff schedule:** the delays requested before retries are
   `base_delay * 2**(k-1)` for k = 1, 2, …, captured via the injected `sleep`. (Req 3.2)
6. **Retried success is still success:** a task that fails then succeeds within the attempt
   budget is counted in both `enqueued` and `retried`, not `failed`. (Req 3.3, 8.4)
7. **Dry-run purity:** with `--no-enqueue`, no Redis client is created and no queue operation is
   performed. (Req 5.2)
8. **Exit rule:** `main` returns 0 iff the crawl had ≥1 success and no task failed persistently.
   (Req 4.3, 4.4)

## Testing strategy

Tests use `pytest` and `fakeredis`; no live Redis, no network (Req 8.1, 8.7). A no-op `sleep` is
injected so retry tests run instantly.

- **`tests/test_enqueue.py`**
  - `with_retry` returns `(result, 1)` on first-try success; never sleeps. (Prop 4)
  - `with_retry` succeeds on the 3rd attempt when the first two raise a transient error; records
    the backoff delays passed to the injected `sleep` as `[base, 2*base]`. (Props 4, 5, 6)
  - `with_retry` raises `EnqueueError` after exactly `max_attempts` when all fail; with
    `max_attempts == 1` it calls once and does not sleep. (Props 4; Req 3.5)
  - `enqueue_tasks` pushes all tasks to a `fakeredis` client; dequeuing returns valid Phase 1
    messages in FIFO order. (Props 1, 2, 3)
  - `enqueue_tasks` with a client whose `lpush` fails transiently N−1 times for one task counts
    that task as `retried` and still `enqueued`. (Prop 6)
  - `enqueue_tasks` with a client whose `lpush` always fails for one task counts it `failed`,
    continues with the others, and `report.all_ok` is False. (Props 1, 8)
- **`tests/test_master_enqueue.py`** (end-to-end through `main`, fixture + fakeredis)
  - `main([... --no-enqueue])` makes zero Redis calls (inject/patch client factory) and exits on
    the crawl rule. (Prop 7, Req 5)
  - `main([...])` against the fixture with a fake client enqueues 20 tasks and exits 0. (Req 2)
  - `main([...])` with a persistently failing client exits non-zero. (Req 4.3)

Tests inject the Redis client / client factory and the `sleep` function so no real server or
delay is involved.

## Design decisions and rationale

- **Retry helper is generic and pure.** `with_retry(operation, policy, sleep=...)` has no Redis
  knowledge beyond the default `retry_on`; it is a few lines, easy to test, and reusable. The
  injected `sleep` keeps tests instant and deterministic while real runs back off for real.
- **Exponential backoff, configurable.** `base_delay * 2**(k-1)` with `--enqueue-retries` (3) and
  `--retry-backoff` (0.5s) satisfies the project's "push reliably with retry logic" while staying
  simple to explain at the defense.
- **Skip-and-log, not fail-fast, per task.** One unroutable task should not discard the tasks
  already pushed; this mirrors Phase 2's per-country isolation and the steering's "avoid message
  loss" intent. Startup connection validation still fails fast for the misconfiguration case.
- **Integrated run with a dry-run escape hatch.** Crawl→enqueue in one command is the natural
  operator flow; `--no-enqueue` preserves the Phase 2 debugging experience with zero Redis
  contact.
- **Connection fields on `CrawlerConfig`.** Phase 2's `CrawlerConfig` does not yet carry
  `redis_host`/`redis_port`/`queue_name`, even though the inherited parser defines those flags.
  Phase 3 adds `redis_host`, `redis_port`, `queue_name` to `CrawlerConfig` (read from the already
  parsed args) so `common.queue.create_client(config)` works unchanged — `create_client` only
  reads `config.redis_host`/`redis_port`. This is a small, backward-compatible extension of the
  dataclass; existing Phase 2 fields and behavior are untouched.
- **Only `redis.RedisError` is transient.** Retrying arbitrary exceptions would mask bugs;
  limiting retries to the queue client's error hierarchy keeps retries meaningful.
