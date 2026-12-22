# Requirements — Phase 1: Queue Setup, CLI Parsing & System Layout

## Introduction

Phase 1 establishes the foundation for the WorkerPool distributed downloader: the project
skeleton, a validated Redis connection, the JSON task-message format, basic enqueue/dequeue
operations, CLI argument parsing, and basic logging. The functional output is a system that
connects to the queue and supports enqueue/dequeue, with tests that demonstrate queue
communication works.

This specification covers **Phase 1 only**. Interfaces are designed so later phases (master
crawler, worker downloads, parallelism, monitoring) can build on them, but no later-phase
behavior is implemented here.

### In scope
- Project structure (`master/`, `worker/`, `common/`, `tests/`, `requirements.txt`).
- Redis connection configuration and validation.
- JSON task message format (`link`, `disk_path`) with build/serialize/parse/validate helpers.
- Basic enqueue and dequeue operations against Redis.
- CLI argument parsing (shared options; thin master/worker entry points for demo).
- Basic logging.
- Tests demonstrating enqueue/dequeue round-trips.

### Out of scope (later phases — do not implement)
- Semrush crawling or HTML parsing.
- Website/page downloading.
- Advanced retry mechanisms, visibility/ack guarantees, dead-letter handling.
- Monitoring dashboards, counters, run summaries.
- Multiple-worker orchestration and scaling behavior.

## Glossary
- **Job / task message:** a JSON object describing one unit of work, containing a `link` and a `disk_path`.
- **Queue:** a single Redis list used as a FIFO job queue.
- **Enqueue:** push a job onto the queue (master side, `LPUSH`).
- **Dequeue:** pop a job from the queue (worker side, `BRPOP`).

## Requirements

### Requirement 1 — Project structure
**User story:** As a developer, I want the agreed project skeleton in place, so that each phase has a clear home and the packages are importable.

#### Acceptance criteria
1. The repository SHALL contain top-level packages `common/`, `master/`, and `worker/`, each with an `__init__.py`.
2. The repository SHALL contain a `tests/` directory for the test suite.
3. The repository SHALL contain a `requirements.txt` declaring `redis`, `requests`, and `beautifulsoup4`, and a `requirements-dev.txt` declaring test dependencies (`pytest`, `fakeredis`).
4. WHEN the packages are imported from the repository root, THEN they SHALL import without error.
5. The structure SHALL match the target layout in `.kiro/steering/structure.md`.

### Requirement 2 — Configuration
**User story:** As an operator, I want connection settings from CLI flags and environment variables, so that I can point the system at a Redis instance without editing code.

#### Acceptance criteria
1. The system SHALL read Redis connection settings (at least host, port, and queue name) from configuration.
2. WHEN an environment variable is set (e.g. `REDIS_HOST`, `REDIS_PORT`), THEN the system SHALL use it as the default for the corresponding setting.
3. WHEN a CLI flag for a setting is provided, THEN it SHALL override the environment variable and the built-in default.
4. WHEN no CLI flag and no environment variable are provided, THEN the system SHALL fall back to documented defaults (host `localhost`, port `6379`, a default queue name).
5. The system SHALL NOT hard-code secrets or hosts anywhere except as documented defaults.

### Requirement 3 — Redis connection and validation
**User story:** As an operator, I want the system to validate the queue connection at startup, so that misconfiguration fails fast with a clear message.

#### Acceptance criteria
1. The system SHALL provide a function in `common/` that creates and returns a Redis client from the configuration.
2. The system SHALL provide a way to validate connectivity (e.g. a `PING`) before performing queue operations.
3. WHEN the connection succeeds, THEN the system SHALL log a success message and continue.
4. WHEN the connection fails, THEN the system SHALL log a clear error and exit with a non-zero status rather than raising an unhandled exception.

### Requirement 4 — JSON task message format
**User story:** As a developer, I want a single defined task-message format with validation, so that master and worker agree on the contract and malformed data is caught early.

#### Acceptance criteria
1. The system SHALL define the task message as a JSON object with the fields `link` (string URL) and `disk_path` (string filesystem path).
2. The system SHALL provide a helper in `common/` to build a task message from a `link` and `disk_path`.
3. The system SHALL provide helpers to serialize a task message to a JSON string and to parse a JSON string back into a task message.
4. WHEN a message is missing a required field, has a wrong-typed field, or is not valid JSON, THEN the parse/validate helper SHALL raise or return a clearly identified validation error (not a bare exception from the JSON layer).
5. The message schema SHALL be defined so later phases can add optional fields without breaking Phase 1 parsing.

### Requirement 5 — Enqueue and dequeue operations
**User story:** As a developer, I want basic enqueue and dequeue operations, so that jobs can be pushed by the master and pulled by the worker through Redis.

#### Acceptance criteria
1. The system SHALL provide an `enqueue` operation in `common/` that serializes a task message and pushes it onto the configured Redis list (`LPUSH`).
2. The system SHALL provide a `dequeue` operation in `common/` that pops a message from the configured Redis list (`BRPOP`) and parses it into a task message.
3. WHEN a job is enqueued and then dequeued, THEN the dequeued task message SHALL equal the enqueued one (round-trip integrity).
4. WHEN multiple jobs are enqueued, THEN dequeue SHALL return them in FIFO order.
5. WHEN the queue is empty, THEN `dequeue` SHALL block up to a configurable timeout (default 5 seconds) and then return an empty/`None` result without error.
6. WHEN a dequeued payload fails message validation, THEN the operation SHALL surface the validation error and SHALL NOT crash the process. (Advanced recovery/retry is deferred to Phase 5.)

### Requirement 6 — CLI argument parsing
**User story:** As an operator, I want master and worker to parse CLI arguments, so that I can configure and run them from the command line.

#### Acceptance criteria
1. The system SHALL provide shared CLI argument parsing in `common/` for Redis host, port, queue name, and log level.
2. The `master` and `worker` packages SHALL each expose a runnable entry point (`python -m master`, `python -m worker`) that uses the shared parser.
3. WHEN `--help` is passed, THEN the entry point SHALL print usage for all supported flags and exit with status 0.
4. WHEN an unknown or invalid flag is passed, THEN the entry point SHALL print an error and exit with a non-zero status.
5. For Phase 1 the entry points SHALL demonstrate connectivity only: `python -m master` validates the connection and enqueues a sample job; `python -m worker` validates the connection, dequeues a job, and logs it. They SHALL NOT implement crawling or downloading.

### Requirement 7 — Basic logging
**User story:** As an operator, I want basic structured logging, so that I can see what the master and worker are doing and diagnose connection or message problems.

#### Acceptance criteria
1. The system SHALL configure logging in `common/` using the stdlib `logging` module.
2. Each log record SHALL include at least a timestamp, level, and a process/component identifier (master or worker).
3. The log level SHALL be configurable via CLI flag and/or environment variable (default `INFO`).
4. The system SHALL log connection validation results, enqueue operations, and dequeue operations at appropriate levels.
5. Logging configuration SHALL NOT require any third-party dependency.

### Requirement 8 — Tests demonstrating queue communication
**User story:** As a developer, I want tests that prove enqueue/dequeue works, so that Phase 1's functional output is verifiable.

#### Acceptance criteria
1. The repository SHALL include tests under `tests/` that cover message build/serialize/parse/validate, and enqueue/dequeue round-trip and FIFO order.
2. The tests SHALL run with `pytest`.
3. The queue tests SHALL run without a live external Redis server — using a fake/in-memory Redis (e.g. `fakeredis`) or an equivalent test double — so the suite is self-contained.
4. WHEN the test suite runs, THEN an enqueue→dequeue round-trip test SHALL pass, demonstrating queue communication.
5. The tests SHALL include at least one case asserting that a malformed message produces a validation error.

## Resolved decisions
1. **Message field name:** `disk_path` (snake_case, Python-idiomatic).
2. **Redis test double:** `fakeredis`, declared in a separate `requirements-dev.txt` so runtime dependencies stay minimal; tests need no live server.
3. **Dequeue timeout default:** `BRPOP` blocks up to 5 seconds (configurable), then returns no result.
4. **Entry-point demo:** `python -m master` enqueues a sample job; `python -m worker` dequeues and logs it — connectivity demonstration only.
