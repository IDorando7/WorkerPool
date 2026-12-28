# Requirements Document

## Introduction

Phase 6 is the final phase of WorkerPool: "Logging, Monitoring & System Polishing". The distributed downloader already works end to end — the master crawls, builds, and enqueues jobs (Phases 2–3), and parallel workers claim, download, retry, recover, and persist pages (Phases 4–5). Both processes already emit basic timestamped, component-tagged log lines through `common/logging_setup.py`, and the master already logs a structured enqueue summary.

This phase refines observability so a run can be understood and defended from its logs alone. It adds three things without changing download or queue behavior:

1. **Consistent structured logging** across master and worker, including an optional machine-readable (JSON-lines) log format and optional file output under a configurable logs directory.
2. **Per-run summaries** for both processes — the master already summarizes crawl and enqueue; the worker gains an equivalent end-of-run summary of what it processed (downloaded, permanently failed, malformed, recovered).
3. **Optional in-memory counters** the worker maintains while running, surfaced in its summary, so processed-task totals are available without external tooling.

Scope is deliberately small (coursework): standard-library `logging` only, no new runtime dependencies, no external monitoring service, no change to the JSON message format or the Redis queue protocol. An optional lightweight monitoring view (periodic counter log) is included as a clearly optional capability.

## Glossary

- **Master**: the scheduler process (`python -m master`) that crawls, builds jobs, and enqueues them.
- **Worker**: a consumer process (`python -m worker`) that claims, downloads, and saves jobs.
- **System**: the master and worker processes collectively, where a requirement applies to both.
- **Run**: a single invocation of the master or a single worker session from startup until it stops (queue drained to the point the process exits, or an interrupt).
- **Log record**: one structured logging line emitted through the shared logging setup, carrying at least a timestamp, level, and component tag.
- **Component tag**: the identifier `master` or `worker` attached to every log record to distinguish the two processes in a shared stream.
- **JSON-lines format**: a log output mode where each log record is one JSON object on its own line.
- **Logs directory**: a configurable filesystem directory under which log files are written when file logging is enabled.
- **Worker summary**: the worker's end-of-run report of counts for downloaded, permanently-failed, malformed, and recovered jobs.
- **Run counters**: in-memory integer tallies the worker increments as it processes jobs during a run.
- **Downloaded job**: a claimed job that was parsed, fetched, and saved to its disk path successfully.
- **Permanently-failed job**: a valid job whose download failed every retry attempt.
- **Malformed job**: a claimed payload that failed message validation and was skipped without a download.
- **Recovered job**: a job found on the worker's in-progress list at startup and reprocessed.

## Requirements

### Requirement 1: Consistent structured log records

**User Story:** As an operator reading a combined log stream, I want every log record from the master and worker to carry a timestamp, level, and component tag in a consistent format, so that I can trace what each process did and tell their output apart.

#### Acceptance Criteria

1.1 THE System SHALL emit every log record with a timestamp, a severity level, and a component tag identifying the originating process as `master` or `worker`.
1.2 THE System SHALL apply one consistent log record format across all records produced within a single run.
1.3 WHEN logging is configured for a process, THE System SHALL route all of that process's log output through the shared logging setup rather than through direct standard-output writes.
1.4 IF an unknown log level name is supplied, THEN THE System SHALL fall back to the informational level rather than failing to start.

### Requirement 2: Selectable human-readable and JSON-lines log formats

**User Story:** As an operator, I want to choose between human-readable logs and machine-readable JSON-lines logs, so that I can read logs directly during development and parse them with tooling when needed.

#### Acceptance Criteria

2.1 THE System SHALL support a human-readable log format and a JSON-lines log format, selectable per run.
2.2 WHERE the JSON-lines format is selected, THE System SHALL emit each log record as a single-line JSON object containing at least the timestamp, level, component tag, and message.
2.3 WHERE no log format is selected, THE System SHALL default to the human-readable format.
2.4 WHILE the JSON-lines format is active, THE System SHALL produce one valid JSON object per line with no interleaved non-JSON text on the log stream.

### Requirement 3: Optional log file output

**User Story:** As an operator, I want logs optionally written to a file under a configurable directory, so that a run's output is retained after the process exits.

#### Acceptance Criteria

3.1 WHERE file logging is enabled, THE System SHALL write log records to a file under the configured logs directory.
3.2 WHERE file logging is enabled, THE System SHALL create the logs directory if it does not already exist.
3.3 WHERE file logging is enabled, THE System SHALL use a per-component file name so master and worker output is written to separate files.
3.4 WHERE file logging is enabled, THE System SHALL also continue emitting log records to the console stream.
3.5 IF the logs directory cannot be created or the log file cannot be opened, THEN THE System SHALL log the failure to the console and continue running without file logging.

### Requirement 4: Worker run counters

**User Story:** As an operator, I want the worker to tally what it processed during a run, so that processed-task totals are available without external tooling.

#### Acceptance Criteria

4.1 WHILE a worker run is in progress, THE Worker SHALL maintain in-memory counters for downloaded, permanently-failed, and malformed jobs.
4.2 WHEN a claimed job is saved successfully, THE Worker SHALL increment the downloaded counter by one.
4.3 WHEN a valid job fails every retry attempt, THE Worker SHALL increment the permanently-failed counter by one.
4.4 WHEN a claimed payload fails message validation, THE Worker SHALL increment the malformed counter by one.
4.5 WHEN a job is reprocessed from the in-progress list at startup, THE Worker SHALL increment the recovered counter by one in addition to its outcome counter.
4.6 THE Worker SHALL count each claimed job under exactly one outcome category.

### Requirement 5: Worker end-of-run summary

**User Story:** As an operator, I want the worker to log a summary when its run ends, so that I can see at a glance how many jobs it downloaded, failed, skipped, and recovered.

#### Acceptance Criteria

5.1 WHEN a worker run ends, THE Worker SHALL log a single summary record reporting the downloaded, permanently-failed, malformed, and recovered counts for that run.
5.2 WHEN a worker run ends after an interrupt, THE Worker SHALL still log the run summary reflecting the jobs processed before the interrupt.
5.3 THE Worker summary SHALL report counts consistent with the run counters defined in Requirement 4.
5.4 WHILE no jobs were processed during the run, THE Worker SHALL log a summary with all counts at zero.

### Requirement 6: Master run summary consistency

**User Story:** As an operator, I want the master to keep reporting its crawl and enqueue summaries in the consistent log format, so that both processes are observable the same way.

#### Acceptance Criteria

6.1 WHEN a master run completes its crawl, THE Master SHALL log a summary reporting the number of pages succeeded, failed, and tasks produced.
6.2 WHEN a master run completes its enqueue step, THE Master SHALL log a summary reporting the number of tasks enqueued, failed, and that needed retries.
6.3 WHERE the enqueue step is skipped, THE Master SHALL log that enqueue was skipped and how many tasks were not pushed.

### Requirement 7: Configuration of logging and monitoring options

**User Story:** As an operator, I want to control the log level, format, file output, and logs directory through CLI flags and environment variables, so that I can adjust observability per run without editing code.

#### Acceptance Criteria

7.1 THE System SHALL accept a log level option controlling the minimum severity of emitted records.
7.2 THE System SHALL accept a log format option selecting the human-readable or JSON-lines format.
7.3 THE System SHALL accept an option to enable file logging and an option to set the logs directory.
7.4 WHERE both a command-line flag and an environment variable set the same logging option, THE System SHALL give the command-line flag precedence over the environment variable, and the environment variable precedence over the built-in default.
7.5 IF an invalid value is supplied for a logging option, THEN THE System SHALL exit with a non-zero status and a message naming the offending option.

### Requirement 8: Optional periodic counter monitoring

**User Story:** As an operator, I want the worker to optionally emit its running counters periodically, so that I can watch progress of a long run without waiting for it to end.

#### Acceptance Criteria

8.1 WHERE periodic counter monitoring is enabled, THE Worker SHALL log its current run counters at the configured interval while the run is in progress.
8.2 WHERE periodic counter monitoring is disabled, THE Worker SHALL emit no periodic counter records and SHALL still log the end-of-run summary.
8.3 WHERE periodic counter monitoring is enabled, THE Worker SHALL continue claiming and processing jobs without being blocked by the periodic logging.

### Requirement 9: Preserve existing download, queue, and message behavior

**User Story:** As a maintainer, I want the observability changes to leave the existing crawl, enqueue, download, retry, recovery, and message behavior unchanged, so that polishing does not introduce regressions.

#### Acceptance Criteria

9.1 THE System SHALL preserve the Phase 1 JSON task-message format of `link` and `disk_path` without adding required fields.
9.2 THE System SHALL preserve the existing Redis queue protocol, including reliable claim, acknowledge, and in-progress recovery.
9.3 THE System SHALL preserve the existing download, retry, and backoff behavior of the worker.
9.4 IF the Redis connection cannot be validated at startup, THEN THE System SHALL continue to log the failure and exit with a non-zero status before processing any job.
9.5 THE System SHALL continue to run its full existing offline test suite without regression.
