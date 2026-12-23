# Requirements Document

## Introduction

Phase 4 turns the worker from a one-shot Phase 1 demo into a running download loop. A single
worker process repeatedly pulls task messages off the Redis queue, downloads the HTML at each
job's `link` over HTTP, and writes the content to the job's `disk_path`. The functional output
is that pages scheduled by the master are downloaded and persisted to the correct folders on
disk.

Phase 4 builds directly on earlier phases and reuses their code without duplicating it:
- `common/queue.py` provides `create_client`, `validate_connection`, and
  `dequeue(client, queue_name, timeout)` which returns a parsed task message, returns `None`
  on an empty-queue timeout, and raises `MessageValidationError` on a malformed payload.
- `common/messages.py` defines the task message: a JSON object with required non-empty string
  fields `link` and `disk_path`.
- `common/config.py` resolves connection and run settings (`redis_host`, `redis_port`,
  `queue_name`, `log_level`, `dequeue_timeout`) with precedence CLI flag > env var > default.
- `common/logging_setup.py` provides `setup_logging(component, level)`.

The new download behavior (HTTP fetch plus save-to-disk) lives in a new module separate from the
queue-consumption loop so it is unit-testable offline. The worker stays a single process in
Phase 4.

### In scope
- Consuming jobs from the queue in a loop: dequeue one job at a time, handle an empty-queue
  timeout, and handle a malformed message by logging and continuing.
- Downloading the content at a job's `link` over HTTP with explicit handling of network errors,
  non-success HTTP status codes, and request timeouts.
- A failed download is logged and the worker continues with the next job rather than crashing.
- Saving downloaded content to the job's `disk_path`, creating parent directories as needed.
- Worker lifecycle and CLI: runnable as `python -m worker`, validating the Redis connection on
  startup and failing fast with a non-zero exit, with connection settings and an HTTP timeout
  taken from config flags/environment variables.
- Separation of the download logic (HTTP + disk-save) from the queue-consumption loop so the
  download logic can be unit-tested without Redis.
- Offline tests using a fake/in-memory Redis and a mocked HTTP layer, writing to temporary
  directories.

### Out of scope (later phases — do not implement)
- Download retries, re-enqueue of failed jobs, and tolerating a worker crash without losing a
  job (Phase 5).
- Running multiple worker instances in parallel and any cross-worker orchestration or scaling
  (Phase 5).
- Hardened malformed-message recovery beyond log-and-continue (Phase 5).
- Structured per-run summaries, processed-task counters, and monitoring (Phase 6).
- Any change to the master, crawler, message format, or queue wrapper.

## Glossary
- **Worker:** the single Phase 4 process started with `python -m worker` that consumes jobs and
  downloads pages.
- **Job / Task message:** the Phase 1 JSON object with non-empty string fields `link` and
  `disk_path`, produced by the master and pushed onto the queue.
- **Dequeue:** one `BRPOP` call via `common.queue.dequeue`, returning a parsed job, `None` on an
  empty-queue timeout, or raising `MessageValidationError` on a malformed payload.
- **Downloader:** the new module that fetches the content at a job's `link` over HTTP and writes
  it to the job's `disk_path`, kept separate from the consumption loop.
- **Download failure:** any of a network error, a request timeout, or a non-success HTTP status
  code (a status code outside the 200–299 range) encountered while fetching a `link`.
- **HTTP timeout:** the configurable maximum number of seconds the Downloader waits for an HTTP
  response before treating the download as failed.
- **Empty-queue timeout:** the case where `dequeue` returns `None` because `BRPOP` blocked for
  the configured `dequeue_timeout` without a job arriving.

## Requirements

### Requirement 1: Connection validation on startup
**User Story:** As an operator, I want the worker to validate the Redis connection before it starts consuming jobs, so that a misconfiguration fails fast with a clear message instead of failing partway through.

#### Acceptance Criteria
1. WHEN the worker starts, THEN THE Worker SHALL validate the Redis connection via `common.queue.validate_connection` before dequeuing any job.
2. IF the connection validation fails, THEN THE Worker SHALL log a clear error and exit with a non-zero status without dequeuing any job.
3. WHEN the connection validation succeeds, THEN THE Worker SHALL proceed to the consumption loop.

### Requirement 2: Consume jobs in a loop
**User Story:** As an operator, I want the worker to continuously pull jobs from the queue, so that scheduled pages are processed as they become available.

#### Acceptance Criteria
1. WHILE the worker is running, THE Worker SHALL repeatedly dequeue one job at a time from the configured queue using `common.queue.dequeue` with the configured `dequeue_timeout`.
2. WHEN `dequeue` returns a valid job, THEN THE Worker SHALL pass the job to the Downloader and then continue the loop to dequeue the next job.
3. WHEN `dequeue` returns `None` on an empty-queue timeout, THEN THE Worker SHALL log that the queue was empty and continue the loop.
4. IF `dequeue` raises `MessageValidationError` for a malformed payload, THEN THE Worker SHALL log the error with its cause and continue the loop without attempting a download.

### Requirement 3: Download page content over HTTP
**User Story:** As an operator, I want the worker to download the HTML at each job's link, so that the scheduled page content is retrieved.

#### Acceptance Criteria
1. WHEN the Downloader receives a job, THEN THE Downloader SHALL issue an HTTP GET request to the job's `link` using `requests`.
2. THE Downloader SHALL apply the configured HTTP timeout to the request.
3. WHEN the HTTP response has a status code in the 200–299 range, THEN THE Downloader SHALL treat the download as successful and return the response content for saving.
4. IF the HTTP response has a status code outside the 200–299 range, THEN THE Downloader SHALL treat the download as a failure, report the `link` and status code, and SHALL NOT write a file for that job.
5. IF the request raises a network error or exceeds the HTTP timeout, THEN THE Downloader SHALL treat the download as a failure and report the `link` and the cause.

### Requirement 4: Save downloaded content to disk
**User Story:** As an operator, I want each downloaded page written to the path the job specifies, so that pages land in the correct folders for later use.

#### Acceptance Criteria
1. WHEN a download succeeds, THEN THE Downloader SHALL write the downloaded content to the job's `disk_path`.
2. WHEN the parent directories of `disk_path` do not exist, THEN THE Downloader SHALL create them before writing the file.
3. WHEN the Downloader writes a file that already exists at `disk_path`, THEN THE Downloader SHALL overwrite it with the newly downloaded content.
4. WHEN the write completes successfully, THEN THE content stored at `disk_path` SHALL equal the downloaded content.
5. IF writing to `disk_path` fails due to a filesystem error, THEN THE Downloader SHALL treat the job as failed and report the `disk_path` and the cause.

### Requirement 5: Per-download error isolation
**User Story:** As an operator, I want one failed download to not stop the worker, so that the remaining jobs are still processed.

#### Acceptance Criteria
1. IF processing a single job fails because of a download failure or a filesystem error, THEN THE Worker SHALL log the failure at error level with the job's `link` and the cause, and SHALL continue with the next job.
2. WHEN a job is processed successfully, THEN THE Worker SHALL log the success with the job's `link` and `disk_path`.
3. WHILE processing jobs, THE Worker SHALL NOT terminate the consumption loop because of a single job's download or filesystem failure.

### Requirement 6: Worker CLI and configuration
**User Story:** As an operator, I want to run and configure the worker from the command line, so that I can point it at a Redis instance and tune the HTTP timeout without editing code.

#### Acceptance Criteria
1. THE Worker SHALL be runnable as `python -m worker`.
2. THE Worker SHALL reuse the shared connection configuration (Redis host, port, queue name) and the `dequeue_timeout`, including their environment-variable defaults.
3. THE Worker SHALL provide a configuration value for the HTTP timeout, settable via a CLI flag with an environment-variable default and a documented built-in default.
4. WHEN `--help` is passed, THEN THE entry point SHALL print usage for all supported flags and exit with status 0.
5. IF an unknown or invalid flag is passed, THEN THE entry point SHALL print an error and exit with a non-zero status.

### Requirement 7: Logging
**User Story:** As an operator, I want structured logs from the worker, so that I can see what was downloaded and diagnose failures.

#### Acceptance Criteria
1. THE Worker SHALL use the Phase 1 logging setup (`common/logging_setup.py`) with the `worker` component identifier.
2. WHEN the worker dequeues and begins processing a job, THEN THE Worker SHALL log the job's `link` at an informational level.
3. WHEN a download and save succeed, THEN THE Worker SHALL log the success with the `link` and `disk_path`.
4. WHEN a job fails for any reason, THEN THE Worker SHALL log the failure at error level with the `link` and the cause.

### Requirement 8: Separation of download logic from the loop
**User Story:** As a developer, I want the download and save logic kept separate from the queue-consumption loop, so that it can be unit-tested offline without Redis.

#### Acceptance Criteria
1. THE download and save behavior SHALL live in a module separate from the queue-consumption loop.
2. THE Downloader SHALL accept a single job (with `link` and `disk_path`) and the HTTP timeout as inputs and SHALL NOT depend on the Redis client or the consumption loop.
3. THE HTTP layer used by the Downloader SHALL be injectable or mockable so that downloads can be tested without live network access.

### Requirement 9: Tests
**User Story:** As a developer, I want offline tests for the worker, so that Phase 4's functional output is verifiable without a live server or network.

#### Acceptance Criteria
1. THE repository SHALL include tests under `tests/` that use a fake/in-memory Redis (e.g. `fakeredis`) and a mocked HTTP layer so the suite runs without a live server or network.
2. THE tests SHALL assert that a successful download writes the downloaded content to the job's `disk_path` under a temporary directory, creating parent directories as needed.
3. THE tests SHALL assert that the content written to `disk_path` equals the content returned by the mocked HTTP layer.
4. THE tests SHALL assert that a non-success HTTP status code is treated as a failure and no file is written for that job.
5. THE tests SHALL assert that a network error or HTTP timeout is treated as a failure and no file is written for that job.
6. THE tests SHALL assert that a malformed message from `dequeue` is logged and the loop continues without attempting a download.
7. THE tests SHALL assert that a single failed job does not stop the worker from processing a subsequent job.
8. THE tests SHALL run with `pytest` and SHALL NOT require network access or a live Redis.
