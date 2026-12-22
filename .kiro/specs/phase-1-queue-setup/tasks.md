# Implementation Plan — Phase 1: Queue Setup, CLI Parsing & System Layout

- [x] 1. Create project skeleton and dependency manifests
  - Create packages `common/`, `master/`, `worker/`, and the `tests/` directory, each with an `__init__.py`.
  - Write `requirements.txt` with `redis`, `requests`, `beautifulsoup4`.
  - Write `requirements-dev.txt` with `pytest`, `fakeredis`.
  - Verify the three packages import without error from the repository root.
  - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5_

- [x] 2. Implement the task-message format and validation in `common/messages.py`
  - Define `MessageValidationError(ValueError)`.
  - Implement `validate_message`, `build_message`, `serialize`, and `parse_message` per the design.
  - Require `link` and `disk_path` as non-empty strings; preserve unknown extra keys; convert JSON and schema errors into `MessageValidationError`.
  - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5_

- [x] 2.1 Write message tests in `tests/test_messages.py`
  - Test `build_message` output, `serialize`→`parse_message` round-trip identity, and that unknown keys survive a round-trip.
  - Test `parse_message` raises `MessageValidationError` for invalid JSON, missing `link`, missing `disk_path`, and non-string fields.
  - Run with `pytest`.
  - _Requirements: 8.1, 8.2, 8.5, 4.4, 4.5_

- [x] 3. Implement configuration in `common/config.py`
  - Define the frozen `Config` dataclass (redis_host, redis_port, queue_name, log_level, dequeue_timeout).
  - Implement `build_arg_parser` with flags `--redis-host`, `--redis-port`, `--queue-name`, `--log-level`, `--dequeue-timeout`, using env vars (`REDIS_HOST`, `REDIS_PORT`, `REDIS_QUEUE`, `LOG_LEVEL`) as argparse defaults and documented built-in defaults as the final fallback.
  - Implement `load_config(argv)` returning a `Config`, enforcing precedence CLI flag > env var > default.
  - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 6.1_

- [x] 4. Implement logging in `common/logging_setup.py`
  - Implement `setup_logging(component, level)` using stdlib `logging` with a format that includes timestamp, level, and component tag; return a named logger.
  - No third-party dependency.
  - _Requirements: 7.1, 7.2, 7.3, 7.5_

- [x] 5. Implement the Redis queue wrapper in `common/queue.py`
  - Implement `create_client(config)` building a `redis.Redis` with `decode_responses=True`.
  - Implement `validate_connection(client)` issuing `PING` and raising `ConnectionError` with a clear message on failure.
  - Implement `enqueue(client, queue_name, message)` using `serialize` + `LPUSH`.
  - Implement `dequeue(client, queue_name, timeout)` using `BRPOP`, returning `parse_message(payload)` or `None` on timeout; let `MessageValidationError` propagate.
  - _Requirements: 3.1, 3.2, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6_

- [x] 5.1 Write queue tests in `tests/test_queue.py` using `fakeredis`
  - Add a fixture (e.g. in `tests/conftest.py`) returning `fakeredis.FakeStrictRedis(decode_responses=True)`.
  - Test enqueue→dequeue round-trip equality, FIFO order across multiple enqueues, empty-queue returns `None` within timeout, and that a manually injected malformed payload makes `dequeue` raise `MessageValidationError`.
  - Run the full suite with `pytest`.
  - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 5.3, 5.4, 5.5, 5.6_

- [x] 6. Implement the master entry point `master/__main__.py`
  - Implement `main(argv)`: `load_config` → `setup_logging("master", ...)` → `create_client` → `validate_connection` (log error and return non-zero on failure).
  - Build one sample task message, `enqueue` it, and log the enqueue at INFO. No crawling.
  - Make it runnable via `python -m master`.
  - _Requirements: 3.3, 3.4, 6.2, 6.3, 6.4, 6.5, 7.4_

- [x] 7. Implement the worker entry point `worker/__main__.py`
  - Implement `main(argv)`: `load_config` → `setup_logging("worker", ...)` → `create_client` → `validate_connection` (log error and return non-zero on failure).
  - `dequeue` one job with the configured timeout; log the job, or log "queue empty" on `None`; catch `MessageValidationError`, log it, and continue without crashing. No downloading.
  - Make it runnable via `python -m worker`.
  - _Requirements: 3.3, 3.4, 5.6, 6.2, 6.3, 6.4, 6.5, 7.4_

- [x] 8. Verify the full Phase 1 functional output
  - Run `pytest` and confirm all message and queue tests pass (self-contained, no live Redis).
  - Confirm `python -m master --help` and `python -m worker --help` print usage and exit 0, and that an invalid flag exits non-zero.
  - _Requirements: 1.4, 6.3, 6.4, 8.2, 8.4_
