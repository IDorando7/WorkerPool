# Design Document

## Overview

Phase 5 makes the Phase 4 worker reliable and horizontally scalable without changing the master,
the message format, or the queue wrapper's public contract. Three concerns are added, each in a
small, testable unit:

1. **Retry with backoff** — a reusable retry driver (mirroring `master/enqueue.py`'s `with_retry`)
   wraps `worker.download.download_job`, retrying retryable `DownloadError`s up to a configured
   maximum with exponential backoff and an injectable `sleep`.
2. **Reliable claim/acknowledge queue flow** — a thin extension of `common/queue.py` adds a
   `claim` (reliable `BRPOPLPUSH`/`BLMOVE` from the main queue onto a per-worker in-progress list)
   and `acknowledge` (remove the finished job from the in-progress list). A job is acknowledged
   only after a terminal outcome, so a crash mid-download leaves it recoverable.
3. **Startup recovery + competing consumers** — on startup each worker drains its own in-progress
   list (finishing an interrupted job) before claiming new jobs; many `python -m worker` processes
   run as competing consumers, each with a unique worker id naming its own in-progress list.

### Key decisions

- **Reliable queue over plain `BRPOP`.** Phase 4 used `BRPOP`, which removes a job from Redis into
  process memory; a crash there loses the job. Phase 5 claims with a single atomic move onto a
  per-worker in-progress list, so the job always lives in Redis until acknowledged. This is the
  standard Redis "reliable queue" pattern and needs no locks, leases, or heartbeats.
- **Per-worker in-progress list, recover only your own.** Each worker owns one in-progress list
  named from its worker id (`{queue_name}:inprogress:{worker_id}`), default `hostname:pid`. A
  worker recovers only its own stranded job. Reassigning a dead peer's job would need a
  reaper/heartbeat and is out of scope for coursework; the trade-off is that a job stranded by a
  worker that never restarts is not auto-reclaimed, which is acceptable here and documented.
- **Reuse the Phase 3 retry shape.** The retry policy and driver intentionally mirror
  `master/enqueue.py` (`RetryPolicy`, `with_retry`, injectable `sleep`) so the codebase keeps one
  retry convention and the defense is easy to explain.
- **Keep `download_job` unchanged.** Retry wraps it from the outside; the Phase 4 download/save
  logic (already property-tested) is reused verbatim.
- **Config stays CLI > env > default.** New flags `--max-attempts`, `--retry-base-delay`, and
  `--worker-id` extend `worker/config.py` the same way `--http-timeout` did.

## Architecture

```mermaid
flowchart LR
  subgraph Redis
    MQ[("main queue\nqueue_name")]
    IP[("in-progress list\nqueue_name:inprogress:worker_id")]
  end
  subgraph "worker process"
    REC[recover_inprogress\n on startup]
    LOOP[run_loop]
    CLAIM[claim\nBRPOPLPUSH]
    PROC[process_claimed\n retry + save]
    ACK[acknowledge\n LREM]
  end
  MQ -- BRPOPLPUSH --> IP
  IP --> REC
  REC --> PROC
  LOOP --> CLAIM --> IP
  IP --> PROC
  PROC -- terminal outcome --> ACK --> IP
  PROC -- download_job --> HTTP[(remote site)]
  PROC -- save_content --> DISK[(disk_path)]
```

Lifecycle of one worker:

```mermaid
sequenceDiagram
  participant W as worker main()
  participant R as Redis
  W->>R: validate_connection (PING)
  W->>R: recover own in-progress list (LRANGE/claim-side read)
  loop while running
    W->>R: claim = BRPOPLPUSH main -> inprogress (timeout)
    alt job claimed
      W->>W: parse + retry(download_job) with backoff
      W->>R: acknowledge (LREM inprogress job)
    else timeout (empty queue)
      W->>W: log empty, continue
    end
  end
```

## Components and interfaces

### `common/queue.py` (extended, additive)

Adds reliable-queue helpers alongside the existing `enqueue`/`dequeue`. The payloads stay JSON
strings (`decode_responses=True`).

```python
def claim(
    client: redis.Redis,
    queue_name: str,
    inprogress_name: str,
    timeout: int = 5,
) -> str | None:
    """Atomically move one job from the main queue onto the in-progress list.

    Uses BRPOPLPUSH (source tail -> in-progress head) so claim order matches the
    FIFO dequeue order. Blocks up to ``timeout`` seconds; returns the raw JSON
    payload string that was moved, or ``None`` on an empty-queue timeout.
    The job remains on ``inprogress_name`` until ``acknowledge`` removes it.
    Parsing is left to the caller so a malformed payload can still be
    acknowledged (removed) rather than lost on the list.
    """

def acknowledge(
    client: redis.Redis,
    inprogress_name: str,
    payload: str,
) -> int:
    """Remove ``payload`` from the in-progress list (LREM count=1). Returns removed count."""

def peek_inprogress(client: redis.Redis, inprogress_name: str) -> list[str]:
    """Return the raw payloads currently on the in-progress list (LRANGE 0 -1), for recovery."""
```

Notes:
- `claim` returns the **raw** payload (not parsed) so that a malformed payload can be acknowledged
  and discarded; `run_loop` parses it with `common.messages.parse_message` and maps
  `MessageValidationError` to the malformed path.
- `BRPOPLPUSH` is used for a blocking claim; `peek_inprogress` is a non-blocking read for recovery.

### `worker/retry.py` (new)

Retry driver specialized for downloads, mirroring `master/enqueue.py` but importing nothing from
master.

```python
@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int       # total tries; 1 = no retry
    base_delay: float       # delay before retry k = base_delay * 2**(k-1)

def download_with_retry(
    job: dict,
    http_timeout: float,
    policy: RetryPolicy,
    *,
    http_get: HttpGet = default_http_get,
    sleep: Callable[[float], None] = time.sleep,
    log: logging.Logger | None = None,
) -> DownloadResult:
    """Call download_job up to policy.max_attempts times.

    Retries on DownloadError, sleeping base_delay*2**(k-1) before retry k and
    never after the final attempt. Returns the DownloadResult on the first
    success. If every attempt fails, re-raises the last DownloadError. Logs each
    retry with the link and attempt number.
    """
```

Retryable scope: all `DownloadError`s are retried (network errors, timeouts, non-2xx, and
filesystem errors). This matches Phase 4, where every download/save failure surfaces as
`DownloadError`; keeping the retry scope simple is appropriate for coursework.

### `worker/config.py` (extended)

`WorkerConfig` gains `max_attempts: int`, `retry_base_delay: float`, and `worker_id: str`.
`load_worker_config` adds three flags with env defaults, keeping precedence CLI > env > default:

| Flag | Env var | Default |
|---|---|---|
| `--max-attempts` | `MAX_ATTEMPTS` | `3` |
| `--retry-base-delay` | `RETRY_BASE_DELAY` | `0.5` |
| `--worker-id` | `WORKER_ID` | `f"{socket.gethostname()}:{os.getpid()}"` |

`inprogress_name` is derived as `f"{queue_name}:inprogress:{worker_id}"` (a helper on the config or
a small function in the worker module).

### `worker/__main__.py` (extended)

- `process_claimed(payload, config, log, *, http_get, sleep) -> bool`: parse `payload`; on
  `MessageValidationError` log and return `False` (caller still acknowledges); otherwise call
  `download_with_retry`; on success log saved; on exhausted `DownloadError` log permanent failure;
  never raise. Returns whether a download was attempted-and-saved (for logging/metrics only).
- `handle_claim(client, payload, config, log, *, http_get, sleep)`: run `process_claimed` then
  **always** `acknowledge(client, inprogress_name, payload)` in a `finally`, so a terminal outcome
  (saved, permanently failed, or malformed) removes the job; an in-flight crash (process death)
  skips the `finally` and leaves the job on the list.
- `recover_inprogress(client, config, log, *, http_get, sleep)`: read `peek_inprogress`; for each
  stranded payload log recovery and run `handle_claim`. Runs before the main loop.
- `run_loop(client, config, log, *, should_continue, http_get, sleep)`: `claim` with
  `dequeue_timeout`; `None` -> log empty and continue; a payload -> `handle_claim`.
- `main(argv)`: `load_worker_config` -> `setup_logging` -> `create_client` ->
  `validate_connection` (exit 1 on failure) -> `recover_inprogress` -> `run_loop`; catch
  `KeyboardInterrupt`, return 0.

## Data models

- **Task message** (unchanged, Phase 1): `{"link": str, "disk_path": str}` as a JSON string on both
  the main queue and the in-progress list.
- **`RetryPolicy`**: `{max_attempts: int >= 1, base_delay: float >= 0}`.
- **In-progress list name**: `f"{queue_name}:inprogress:{worker_id}"`, one Redis list per worker,
  holding at most one in-flight payload at a time under normal operation (a recovered list may hold
  one stranded payload from a prior run).

## Error handling

| Condition | Handling |
|---|---|
| Retryable download failure, attempts remain | Sleep backoff, retry; log retry with link + attempt number (Req 1.1, 1.2, 9.2) |
| Download fails every attempt | Re-raise last `DownloadError`; caller logs permanent failure, acknowledges, continues (Req 1.4, 4.2, 8.3) |
| Malformed claimed/recovered payload | Log with cause, no download, acknowledge (remove) so it does not stick (Req 5.3, 6.1, 6.2, 6.3) |
| Empty main queue (claim timeout) | Log empty, continue; in-progress unchanged (Req 3.3) |
| Worker dies mid-download | No acknowledge runs; job stays on in-progress; recovered next startup (Req 4.4, 5.1) |
| Redis unreachable on startup | `validate_connection` raises; log and exit non-zero before any claim (Req 8.1) |
| Filesystem error on save | Surfaces as `DownloadError`, retried then treated as permanent failure (Req 4.2, 8.2) |

Acknowledge-in-`finally` is the key invariant: every terminal path removes the job exactly once,
and only an abrupt process death (which skips `finally`) leaves it for recovery.

## Testing strategy

Offline only, with `fakeredis` and a mocked `http_get`; `sleep` is replaced by a recorder so no
real backoff delay is incurred. Property-based tests use **Hypothesis** (added to
`requirements-dev.txt`) with at least 100 examples per property; example, edge-case, and
integration criteria use plain `pytest` with `caplog` and `tmp_path`.

- **Property tests** (Hypothesis, >= 100 iterations): retry attempt-count and backoff sequence,
  claim→acknowledge round-trip leaving the list empty, unacknowledged claim staying on the list,
  malformed-claim acknowledge idempotence, and exactly-once delivery across two workers.
- **Example/integration tests** (`pytest`): config precedence for the three new flags, startup
  recovery ordering, malformed handling, connection-failure exit, `--help` lists new flags,
  and logging assertions for retry/recovery/terminal outcomes.
- **Regression**: the full Phase 1–4 suite must keep passing unchanged.

Libraries: `hypothesis` (property tests), `fakeredis` (in-memory Redis), stdlib `unittest.mock`
for the HTTP layer. Map: one `@given` property test per correctness property below.

## Correctness Properties

### Property 1: Retry attempt count is bounded and exact
For any `max_attempts >= 1` and any failure pattern, `download_with_retry` calls `download_job`
exactly `min(first_success_index, max_attempts)` times: it stops at the first success and otherwise
makes exactly `max_attempts` calls, never more and never fewer.
**Validates: Requirements 1.1, 1.3, 1.4, 2.4**

### Property 2: Backoff sequence and count are deterministic
For any `max_attempts >= 1`, `base_delay >= 0`, and a download that fails `f` times before success
(or always), the recorded sleep delays are exactly `[base_delay * 2**(k-1) for k in 1..(attempts_used-1)]`:
one fewer sleep than attempts made, geometrically increasing, with no sleep after the final attempt.
**Validates: Requirements 1.2, 1.5, 2.4**

### Property 3: Claim then acknowledge is a round trip to empty
For any valid job enqueued on the main queue, after `claim` moves it to the in-progress list and
`acknowledge` removes the claimed payload, the in-progress list is empty and the main queue is
unchanged for the rest of its contents.
**Validates: Requirements 3.1, 4.1, 5.2**

### Property 4: An unacknowledged claim is never lost
For any valid job, after `claim` moves it onto the in-progress list and no `acknowledge` is called
(a simulated crash), the job's payload is still present on that worker's in-progress list.
**Validates: Requirements 4.3, 4.4**

### Property 5: Malformed payloads are always acknowledged (idempotent cleanup)
For any claimed payload that fails `parse_message`, handling it removes it from the in-progress
list and triggers no download, leaving the in-progress list empty regardless of the payload bytes.
**Validates: Requirements 6.1, 6.2**

### Property 6: Exactly-once delivery across competing consumers
For any set of distinct valid jobs preloaded on one main queue drained by two workers with distinct
worker ids, the multiset of jobs reaching a terminal outcome across both workers equals the input
set exactly: every job is processed once, none is duplicated, and none is lost.
**Validates: Requirements 7.1**
