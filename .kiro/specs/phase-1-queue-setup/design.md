# Design — Phase 1: Queue Setup, CLI Parsing & System Layout

## Overview

Phase 1 delivers the shared foundation that every later phase builds on: a package skeleton,
configuration from CLI flags and environment variables, a validated Redis connection, a defined
JSON task-message format, basic enqueue/dequeue operations, logging, and a self-contained test
suite.

The design keeps all shared logic in `common/` as small, independently testable functions. The
`master` and `worker` packages are thin entry points that wire `common/` together to demonstrate
queue connectivity. There are no classes where a function suffices, no abstraction layers, and no
third-party dependency beyond `redis` (runtime) and `pytest`/`fakeredis` (dev). This matches the
"simple, modular, easy to explain" rule in the steering.

### Design principles
- **One home for shared logic:** master and worker never import each other; they share `common/` and communicate only through Redis.
- **Functions over frameworks:** plain functions and a small frozen config dataclass; no DI, no base classes.
- **Fail fast, log clearly:** connection problems exit non-zero with a readable message.
- **Extensible contract:** the message format tolerates extra fields so Phase 2+ can add metadata without breaking Phase 1.

## Architecture

```
                         CLI flags + env vars
                                  │
                                  ▼
                         common.config.load_config()
                                  │  Config(host, port, queue, log_level, timeout)
                                  ▼
        ┌─────────────────────────────────────────────────────┐
        │                     common/                          │
        │  config    logging_setup    messages    queue        │
        └───────┬───────────────────────────────────┬─────────┘
                │ create_client / validate           │ enqueue / dequeue
                ▼                                     ▼
          ┌───────────┐                        ┌───────────┐
          │  master   │   ───── LPUSH ─────▶   │   Redis   │
          │ (__main__)│                        │   list    │
          └───────────┘   ◀──── BRPOP ─────    └─────┬─────┘
                                                     │
                                               ┌───────────┐
                                               │  worker   │
                                               │ (__main__)│
                                               └───────────┘
```

Data flow for the Phase 1 demo:
1. `load_config()` merges defaults ← env vars ← CLI flags into a `Config`.
2. `setup_logging()` configures the root logger with a component tag.
3. `create_client()` + `validate_connection()` confirm Redis is reachable (fail fast otherwise).
4. Master: `build_message()` → `enqueue()` (`LPUSH`).
5. Worker: `dequeue()` (`BRPOP`) → `parse_message()` → log.

## Components and interfaces

All modules live under `common/`. Signatures below are the Phase 1 contract.

### `common/config.py`
Resolves configuration with precedence **CLI flag > environment variable > default**.

```python
@dataclass(frozen=True)
class Config:
    redis_host: str      # default "localhost", env REDIS_HOST
    redis_port: int      # default 6379,        env REDIS_PORT
    queue_name: str      # default "workerpool:jobs", env REDIS_QUEUE
    log_level: str       # default "INFO",      env LOG_LEVEL
    dequeue_timeout: int # default 5 (seconds)

def build_arg_parser(description: str) -> argparse.ArgumentParser:
    """Shared parser: --redis-host --redis-port --queue-name --log-level [--dequeue-timeout]."""

def load_config(argv: list[str] | None = None) -> Config:
    """Parse argv with the shared parser, fall back to env vars, then to defaults."""
```

Rationale: a single frozen dataclass is the whole configuration surface — easy to pass around and
easy to explain. Env-var defaults are injected as `argparse` defaults so precedence falls out of
`argparse` naturally. (Req 2, Req 6.1)

### `common/logging_setup.py`
```python
def setup_logging(component: str, level: str = "INFO") -> logging.Logger:
    """Configure the root logger with format
    '%(asctime)s %(levelname)s [component] %(message)s' and return a named logger."""
```
Uses only stdlib `logging`. `component` is `"master"` or `"worker"`. (Req 7)

### `common/messages.py`
Defines the task-message contract and its validation.

```python
class MessageValidationError(ValueError):
    """Raised when a payload is not a valid task message."""

def build_message(link: str, disk_path: str) -> dict:
    """Return {"link": link, "disk_path": disk_path} after type checks."""

def serialize(message: dict) -> str:
    """Validate then json.dumps."""

def parse_message(raw: str | bytes) -> dict:
    """json.loads then validate; raise MessageValidationError on any problem."""

def validate_message(message: dict) -> dict:
    """Ensure 'link' and 'disk_path' are present non-empty strings; return the message."""
```

Contract: required fields `link` and `disk_path` (both non-empty `str`). Unknown extra keys are
**preserved, not rejected**, so later phases can add optional metadata (Req 4.5). `parse_message`
converts `json.JSONDecodeError` and schema problems into `MessageValidationError` so callers catch
one error type (Req 4.4).

### `common/queue.py`
Thin wrapper over the `redis` client for the single-list queue.

```python
def create_client(config: Config) -> redis.Redis:
    """Build a redis.Redis from config (decode_responses=True)."""

def validate_connection(client: redis.Redis) -> None:
    """PING; raise ConnectionError with a clear message on failure."""

def enqueue(client: redis.Redis, queue_name: str, message: dict) -> None:
    """serialize(message) then LPUSH onto queue_name."""

def dequeue(client: redis.Redis, queue_name: str, timeout: int = 5) -> dict | None:
    """BRPOP with timeout; return parse_message(payload) or None on timeout."""
```

`LPUSH` + `BRPOP` on the right end gives FIFO order (Req 5.4). `BRPOP` blocking with `timeout`
returns `None` when empty (Req 5.5). A `MessageValidationError` from `parse_message` propagates to
the caller (the entry point logs it) without killing the process via an unhandled crash (Req 5.6).

### `master/__main__.py`
```python
def main(argv=None) -> int:
    config = load_config(argv)
    log = setup_logging("master", config.log_level)
    client = create_client(config)
    try:
        validate_connection(client)
    except ConnectionError as e:
        log.error("Redis connection failed: %s", e)
        return 1
    msg = build_message("https://example.com", "downloads/example.com/index.html")
    enqueue(client, config.queue_name, msg)
    log.info("Enqueued sample job: %s", msg)
    return 0
```
Entry point runnable as `python -m master`. Phase 1: validate + enqueue one sample job only — no
crawling (Req 6.2, 6.5).

### `worker/__main__.py`
```python
def main(argv=None) -> int:
    config = load_config(argv)
    log = setup_logging("worker", config.log_level)
    client = create_client(config)
    try:
        validate_connection(client)
    except ConnectionError as e:
        log.error("Redis connection failed: %s", e)
        return 1
    try:
        job = dequeue(client, config.queue_name, config.dequeue_timeout)
    except MessageValidationError as e:
        log.error("Discarded malformed message: %s", e)
        return 0
    if job is None:
        log.info("Queue empty (timeout)")
    else:
        log.info("Dequeued job: %s", job)
    return 0
```
Runnable as `python -m worker`. Phase 1: validate + dequeue one job and log it — no downloading
(Req 6.2, 6.5).

## Project layout

```
.
├── common/
│   ├── __init__.py
│   ├── config.py
│   ├── logging_setup.py
│   ├── messages.py
│   └── queue.py
├── master/
│   ├── __init__.py
│   └── __main__.py
├── worker/
│   ├── __init__.py
│   └── __main__.py
├── tests/
│   ├── __init__.py
│   ├── test_messages.py
│   └── test_queue.py
├── requirements.txt          # redis, requests, beautifulsoup4
└── requirements-dev.txt      # pytest, fakeredis
```

`requests` and `beautifulsoup4` are declared now (Req 1.3) but unused until Phase 2. (Req 1, matches
steering layout.)

## Error handling

| Situation | Handling | Requirement |
|---|---|---|
| Redis unreachable at startup | `validate_connection` raises `ConnectionError`; entry point logs and returns non-zero | 3.4 |
| Invalid CLI flag | `argparse` prints error and exits non-zero | 6.4 |
| `--help` | `argparse` prints usage, exits 0 | 6.3 |
| Malformed JSON / missing field on dequeue | `parse_message` raises `MessageValidationError`; caller logs, does not crash | 4.4, 5.6 |
| Empty queue | `dequeue` returns `None` after timeout | 5.5 |

Advanced retry, re-enqueue, and dead-letter handling are deliberately **out of scope** (deferred to
Phase 5).

## Testing strategy

Tests use `pytest` and `fakeredis` so the suite runs with no live server (Req 8.2, 8.3).

- **`tests/test_messages.py`**
  - `build_message` returns the expected dict; round-trip `serialize` → `parse_message` is identity.
  - `parse_message` raises `MessageValidationError` on invalid JSON, missing `link`, missing `disk_path`, and non-string fields (Req 8.5).
  - Extra unknown keys survive a round-trip (Req 4.5).
- **`tests/test_queue.py`** (client = `fakeredis.FakeStrictRedis(decode_responses=True)`)
  - Enqueue→dequeue round-trip returns an equal message (Req 5.3, 8.4).
  - FIFO order across multiple enqueues (Req 5.4).
  - `dequeue` on an empty queue returns `None` within the timeout (Req 5.5).
  - A manually injected malformed payload makes `dequeue` raise `MessageValidationError` (Req 5.6).

A `conftest.py` may provide a fixture returning a fresh fake client per test.

## Design decisions and rationale

- **Single Redis list, not Streams/pub-sub.** A list with `LPUSH`/`BRPOP` is the simplest structure that satisfies FIFO enqueue/dequeue and is trivial to explain. Stronger delivery guarantees belong to Phase 5.
- **`decode_responses=True`.** Work with `str` throughout; avoids scattering `.decode()` calls.
- **Functions + one dataclass, no classes for the queue.** Keeps the surface minimal and directly testable; no state to manage beyond the Redis client.
- **Preserve unknown message keys.** Forward-compatible with later phases (storage metadata, country, retry count) without a Phase 1 schema change.
- **Env defaults via argparse.** Precedence (flag > env > default) emerges from one mechanism instead of hand-rolled merging.
