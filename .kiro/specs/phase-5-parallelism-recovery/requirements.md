# Requirements Document

## Introduction

Phase 5 turns the single, best-effort Phase 4 worker into a reliable, horizontally scalable
downloader. It adds three capabilities the earlier phases explicitly deferred: retrying a failed
download with backoff before giving up, running the job through a reliable queueing pattern so a
job is not lost when a worker crashes mid-download, and running several worker processes in
parallel against one queue as competing consumers. The functional output is that the system
handles parallel load, retries transient failures, and never silently drops a job.

Phase 5 builds directly on earlier phases and reuses their code without duplicating it:
- `common/queue.py` provides `create_client`, `validate_connection`, `enqueue` (`LPUSH`), and
  `dequeue` (`BRPOP`) over a single Redis list used as a FIFO queue, with payloads parsed and
  validated by `common/messages.py`.
- `common/messages.py` defines the task message: a JSON object with required non-empty string
  fields `link` and `disk_path`; `parse_message` raises `MessageValidationError` on a malformed
  payload.
- `common/config.py` resolves connection and run settings with precedence
  CLI flag > env var > default, and `worker/config.py` extends it with `http_timeout`.
- `worker/download.py` provides `download_job(job, http_timeout, *, http_get)` which raises
  `DownloadError` on a non-2xx status, a network error, an HTTP timeout, or a filesystem error.
- `worker/__main__.py` provides the `process_job` / `run_loop` / `main` consumption loop.
- `master/enqueue.py` already demonstrates the retry pattern this phase mirrors: a `RetryPolicy`
  (`max_attempts` + exponential `base_delay`) driven by a `with_retry` helper with an injectable
  `sleep`.

### Reliable-queue design chosen for this phase
To avoid losing a job when a worker crashes mid-download, Phase 5 claims each job with a reliable
move from the main queue onto a per-worker in-progress list (Redis `BRPOPLPUSH` / `BLMOVE`
semantics), processes it, and removes it from the in-progress list only after the job reaches a
terminal outcome (saved, or failed after exhausting retries). A worker that dies mid-download
leaves the job on its in-progress list so it is not lost. On a clean startup a worker recovers any
job stranded on its own in-progress list and processes it before consuming new jobs.

### In scope
- Retrying a failed download with a bounded number of attempts and exponential backoff before the
  job is treated as permanently failed, configurable from the CLI/environment.
- A reliable claim/acknowledge queue flow so an in-flight job survives a worker crash: claim via a
  reliable move onto a per-worker in-progress list, acknowledge by removing it only after a
  terminal outcome.
- Recovering a job left on this worker's own in-progress list from a previous crashed run, on
  startup, before consuming new jobs.
- Running multiple worker processes in parallel against one queue as competing consumers, with each
  job processed by exactly one worker and each worker using its own isolated in-progress list.
- Per-worker identity so in-progress lists do not collide across concurrent workers.
- Preserving all Phase 4 behavior: connection validation on startup, per-job error isolation
  (one failure never stops the loop), saving to `disk_path`, structured logging, and CLI/config
  conventions.
- Offline tests using a fake/in-memory Redis and a mocked HTTP layer, with no real backoff delay.

### Out of scope (later phase — do not implement)
- Structured per-run summaries, processed-task counters, and any monitoring dashboard (Phase 6).
- Changes to the master, crawler, or the task message format.
- A supervisor/launcher process that spawns N workers from one command (parallelism is achieved by
  running several `python -m worker` processes).
- A global dead-letter queue shared across workers, or reassigning another worker's stranded
  in-progress job (each worker only recovers its own).
- Distributed coordination beyond Redis list operations (no locks, leases, or heartbeats).

## Glossary
- **Worker:** a process started with `python -m worker` that competes with other workers to consume
  and download jobs from the shared queue.
- **Worker id:** a value identifying one worker instance, used to name that worker's in-progress
  list so concurrent workers do not collide.
- **Job / Task message:** the Phase 1 JSON object with non-empty string fields `link` and
  `disk_path`.
- **Main queue:** the shared Redis list (`queue_name`) that the master fills and workers drain.
- **In-progress list:** a per-worker Redis list holding the single job a worker has claimed but not
  yet acknowledged, used to avoid message loss on a crash.
- **Claim:** a reliable move of one job from the main queue onto the worker's in-progress list in a
  single Redis operation (`BRPOPLPUSH` / `BLMOVE`), so the job is never only in memory.
- **Acknowledge:** removing the claimed job from the in-progress list after it reaches a terminal
  outcome.
- **Terminal outcome:** either a successful save, or a download that has failed after exhausting all
  retry attempts.
- **Download attempt:** one call to the Phase 4 `download_job` for a job.
- **Retry policy:** the bounded `max_attempts` and exponential `base_delay` governing how a failed
  download is retried, in the style of the Phase 3 `RetryPolicy`.
- **Recovery:** on startup, processing any job already present on this worker's own in-progress list
  before claiming new jobs from the main queue.
- **Competing consumers:** multiple workers reading from one main queue such that each job is
  delivered to exactly one worker.

## Requirements

### Requirement 1: Retry a failed download with backoff
**User Story:** As an operator, I want a failed download retried a few times with increasing delays before giving up, so that transient network errors do not cause a page to be dropped.

#### Acceptance Criteria
1. WHEN a download attempt for a job fails with a retryable failure, THE Worker SHALL retry the download up to the configured maximum number of attempts.
2. WHILE retrying a download, THE Worker SHALL wait an exponentially increasing backoff delay before each retry and SHALL NOT wait after the final attempt.
3. WHEN a download attempt succeeds on or before the final attempt, THEN THE Worker SHALL save the content and stop retrying that job.
4. IF every attempt up to the maximum fails, THEN THE Worker SHALL treat the job as permanently failed, log the `link` and the last cause at error level, and continue with the next job.
5. WHERE the retry delay is applied, THE Worker SHALL obtain the delay through an injectable sleep dependency so tests incur no real delay.

### Requirement 2: Configure the retry policy
**User Story:** As an operator, I want to tune the retry count and backoff from the command line, so that I can adapt the worker to flaky or fast networks without editing code.

#### Acceptance Criteria
1. THE Worker SHALL provide a configuration value for the maximum download attempts, settable via a CLI flag with an environment-variable default and a documented built-in default.
2. THE Worker SHALL provide a configuration value for the retry base backoff delay, settable via a CLI flag with an environment-variable default and a documented built-in default.
3. THE Worker SHALL resolve these values with precedence CLI flag > environment variable > documented default, consistent with the existing configuration convention.
4. WHERE the maximum attempts is configured to 1, THE Worker SHALL perform exactly one download attempt with no retry and no backoff wait.

### Requirement 3: Reliably claim a job
**User Story:** As an operator, I want each worker to claim a job off the queue in a way that does not lose it if the worker crashes, so that no scheduled page is silently dropped.

#### Acceptance Criteria
1. WHILE the worker is running, THE Worker SHALL claim one job at a time by atomically moving it from the main queue onto this worker's in-progress list using a single reliable Redis move operation with the configured dequeue timeout.
2. WHEN the claim move returns a job, THEN THE Worker SHALL parse and validate it and then process it.
3. WHEN the claim times out on an empty main queue, THEN THE Worker SHALL log that the queue was empty and continue the loop without changing any in-progress list.
4. THE Worker SHALL use an in-progress list name that is unique to this worker instance so concurrent workers never share an in-progress list.

### Requirement 4: Acknowledge only after a terminal outcome
**User Story:** As an operator, I want a claimed job removed from its in-progress list only once it is finished, so that a crash mid-download leaves the job recoverable rather than lost.

#### Acceptance Criteria
1. WHEN a claimed job is saved successfully, THEN THE Worker SHALL remove that job from its in-progress list.
2. WHEN a claimed job has failed after exhausting all retry attempts, THEN THE Worker SHALL remove that job from its in-progress list.
3. WHILE a download for a claimed job is still being attempted or retried, THE Worker SHALL leave the job on its in-progress list.
4. IF the worker process stops after claiming a job but before a terminal outcome, THEN THE job SHALL remain on that worker's in-progress list so it is not lost.

### Requirement 5: Recover a stranded job on startup
**User Story:** As an operator, I want a restarted worker to finish any job it had claimed before it crashed, so that an interrupted download is completed instead of being abandoned.

#### Acceptance Criteria
1. WHEN the worker starts and its own in-progress list already holds a job, THEN THE Worker SHALL process that job before claiming any new job from the main queue.
2. WHEN a recovered job reaches a terminal outcome, THEN THE Worker SHALL remove it from its in-progress list.
3. IF a job on the in-progress list is malformed, THEN THE Worker SHALL log the error with its cause and remove it from the in-progress list without attempting a download.
4. WHEN the worker starts and its own in-progress list is empty, THEN THE Worker SHALL proceed directly to claiming new jobs.

### Requirement 6: Malformed claimed message handling
**User Story:** As an operator, I want a malformed claimed message discarded safely, so that a bad payload neither crashes a worker nor stays stuck on an in-progress list forever.

#### Acceptance Criteria
1. IF a claimed payload cannot be parsed or validated, THEN THE Worker SHALL log the error with its cause and SHALL NOT attempt a download for it.
2. WHEN a claimed payload is malformed, THEN THE Worker SHALL remove it from its in-progress list so the list does not retain the bad payload.
3. WHILE handling a malformed claimed payload, THE Worker SHALL continue the consumption loop.

### Requirement 7: Parallel competing consumers
**User Story:** As an operator, I want to run several worker processes against one queue, so that pages download in parallel and throughput scales with the number of workers.

#### Acceptance Criteria
1. WHERE several workers run against the same main queue, THE system SHALL deliver each job to exactly one worker.
2. WHILE multiple workers run concurrently, THE system SHALL keep each worker's in-progress list isolated from the others' through per-worker in-progress list names.
3. WHEN a worker finishes a job, THEN THE Worker SHALL claim the next available job from the main queue without coordinating with other workers beyond the shared queue.
4. THE Worker SHALL allow its worker id to be set from configuration and SHALL otherwise derive a unique default id per process.

### Requirement 8: Preserve Phase 4 behavior
**User Story:** As an operator, I want Phase 5 to keep the existing worker behavior intact, so that reliability and scaling are added without regressions.

#### Acceptance Criteria
1. WHEN the worker starts, THEN THE Worker SHALL validate the Redis connection before claiming any job and exit non-zero on failure, as in Phase 4.
2. WHEN a download succeeds, THEN THE Worker SHALL write the content to the job's `disk_path`, creating parent directories and overwriting any existing file, as in Phase 4.
3. WHILE processing jobs, THE Worker SHALL NOT terminate the consumption loop because of a single job's download, filesystem, or malformed-message failure.
4. THE Worker SHALL remain runnable as `python -m worker` and SHALL keep the Phase 4 connection, queue, log-level, dequeue-timeout, and HTTP-timeout configuration flags and their environment defaults.
5. WHEN `--help` is passed, THEN THE entry point SHALL print usage for all supported flags, including the new retry and worker-id flags, and exit with status 0.

### Requirement 9: Logging
**User Story:** As an operator, I want structured logs covering retries, recovery, and parallel operation, so that I can see what each worker is doing and diagnose failures.

#### Acceptance Criteria
1. THE Worker SHALL use the Phase 1 logging setup (`common/logging_setup.py`) with the `worker` component identifier.
2. WHEN a download is retried, THEN THE Worker SHALL log the `link`, the attempt number, and that a retry is occurring.
3. WHEN a job is recovered from the in-progress list on startup, THEN THE Worker SHALL log that recovery with the job's `link`.
4. WHEN a job reaches a terminal outcome, THEN THE Worker SHALL log the outcome (saved with `link` and `disk_path`, or permanently failed with `link` and the last cause).

### Requirement 10: Tests
**User Story:** As a developer, I want offline tests for retry, reliable queueing, recovery, and parallel claiming, so that Phase 5's functional output is verifiable without a live server or network.

#### Acceptance Criteria
1. THE repository SHALL include tests under `tests/` that use a fake/in-memory Redis (e.g. `fakeredis`) and a mocked HTTP layer so the suite runs without a live server or network and with no real backoff delay.
2. THE tests SHALL assert that a download failing then succeeding within the attempt limit results in one saved file and the expected number of attempts.
3. THE tests SHALL assert that a download failing on every attempt exhausts the configured attempts, writes no file, and is treated as permanently failed.
4. THE tests SHALL assert that a successfully processed job leaves this worker's in-progress list empty.
5. THE tests SHALL assert that a job present on the worker's in-progress list at startup is recovered and processed before new jobs are claimed.
6. THE tests SHALL assert that a job left on the in-progress list after a simulated crash (no acknowledge) is not lost and is recovered on the next startup.
7. THE tests SHALL assert that a malformed claimed payload is logged, not downloaded, and removed from the in-progress list.
8. THE tests SHALL assert that with two workers claiming from one preloaded queue, each job is processed exactly once across the workers.
9. THE tests SHALL run with `pytest` and SHALL NOT require network access or a live Redis.
