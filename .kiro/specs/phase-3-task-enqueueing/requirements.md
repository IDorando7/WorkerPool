# Requirements Document

## Introduction

Phase 3 makes the master actually schedule work: after the Phase 2 crawler produces task
messages in memory, the master pushes each one onto the Redis queue reliably, retrying
transient failures, logging each outcome, and ending with a per-run summary. The functional
output is a queue that contains all successfully enqueued download tasks with correct metadata.

Phase 3 builds directly on Phase 1 (`common/queue.py` provides `create_client`,
`validate_connection`, and `enqueue`; `common/messages.py` defines the message format) and
Phase 2 (`master/crawler.run_crawl` returns a `CrawlResult` whose `tasks` are valid Phase 1
messages). Enqueueing is **integrated into the master run**: `python -m master` crawls and then
enqueues in a single invocation, with a flag to skip the enqueue step for debugging.

### In scope
- Validating the Redis connection before enqueueing (fail fast on misconfiguration).
- Pushing each crawled task message onto the configured Redis list with `LPUSH`.
- Retrying a failed enqueue with exponential backoff, a configurable attempt count and base delay.
- Skip-and-log handling: a task that fails every attempt is logged and the run continues.
- A per-run enqueue summary (tasks enqueued, tasks failed) and a non-zero exit when any task failed.
- A flag to skip enqueueing (crawl-only / dry run) for debugging.
- CLI flags for retry count and backoff, reusing the Phase 1 shared connection flags.
- Tests using a fake/in-memory Redis, including a simulated transient failure that succeeds on retry.

### Out of scope (later phases — do not implement)
- Worker-side consumption or downloading of pages (Phase 4).
- Multiple-worker orchestration, scaling, and recovery beyond enqueue retry (Phase 5).
- Dead-letter queues, acknowledgements, or visibility guarantees.
- Monitoring dashboards; only per-run logging/summary is in scope (Phase 6).
- Changing the crawler's parsing or path logic (Phase 2, unchanged).

## Glossary
- **Task message:** the Phase 1 JSON object (`link`, `disk_path`) produced by the crawler.
- **Enqueue:** serialize a task message and push it onto the Redis list with `LPUSH`
  (`common.queue.enqueue`).
- **Attempt:** one call to push a single task; the first try plus any retries.
- **Exponential backoff:** the delay before retry *k* is `base_delay * 2**(k-1)` seconds
  (first retry waits `base_delay`, second waits `2*base_delay`, and so on).
- **Transient failure:** a Redis error on an enqueue that may succeed if retried
  (e.g. a brief connection drop), surfaced as a `redis` exception.
- **Persistent failure:** a task that still fails after its last allowed attempt.
- **Enqueue summary:** the end-of-run log line reporting how many tasks were enqueued and how
  many failed.
- **Dry run:** a master invocation that crawls but does not enqueue, used for debugging.

## Requirements

### Requirement 1: Connection validation before enqueueing
**User Story:** As an operator, I want the master to validate the Redis connection before it starts pushing tasks, so that a misconfiguration fails fast with a clear message instead of failing partway through.

#### Acceptance Criteria
1. WHEN the master is about to enqueue and enqueueing is not skipped, THEN THE master SHALL validate the Redis connection (e.g. a `PING`) before pushing any task.
2. IF the connection validation fails, THEN THE master SHALL log a clear error and exit with a non-zero status without attempting to enqueue.
3. WHEN the connection validation succeeds, THEN THE master SHALL log a success message and proceed to enqueue.

### Requirement 2: Enqueue all crawled tasks
**User Story:** As an operator, I want every task the crawler produced to be pushed onto the queue, so that workers can later download all scheduled pages.

#### Acceptance Criteria
1. WHEN the crawl produces a list of task messages, THEN THE master SHALL attempt to enqueue each task message onto the configured Redis list using `LPUSH` via `common.queue.enqueue`.
2. THE master SHALL enqueue the tasks in the order the crawler produced them.
3. WHEN a task message is enqueued, THEN its serialized payload on the queue SHALL be a valid Phase 1 message preserving the `link` and `disk_path` fields.
4. WHEN the crawl produced zero tasks, THEN THE master SHALL enqueue nothing, log that there was nothing to enqueue, and complete without error.

### Requirement 3: Retry with exponential backoff
**User Story:** As an operator, I want failed pushes retried automatically, so that a brief Redis hiccup does not drop tasks.

#### Acceptance Criteria
1. WHEN an enqueue attempt for a task fails with a transient Redis error, THEN THE master SHALL retry that task up to a configurable maximum number of attempts.
2. THE master SHALL wait an exponentially increasing delay between attempts, computed from a configurable base delay (`base_delay * 2**(k-1)` before the k-th retry).
3. WHEN a retried attempt succeeds, THEN THE master SHALL count that task as enqueued and SHALL log that it succeeded after retries.
4. THE maximum attempt count and base delay SHALL be configurable, with documented defaults.
5. WHEN the configured attempt count is 1, THEN THE master SHALL attempt each task exactly once with no retry and no delay.

### Requirement 4: Skip-and-log on persistent failure
**User Story:** As an operator, I want one task that cannot be pushed to not abort the whole run, so that the remaining tasks still make it onto the queue.

#### Acceptance Criteria
1. IF a task still fails after its last allowed attempt, THEN THE master SHALL log a clear error identifying the task (at least its `link`) and the cause, and SHALL continue with the remaining tasks.
2. WHILE enqueueing the task list, THE master SHALL count each task as either enqueued or failed.
3. WHEN at least one task fails persistently, THEN THE master SHALL exit with a non-zero status after attempting all tasks.
4. WHEN every task is enqueued successfully, THEN THE master SHALL exit with status 0 (subject to the crawl-side exit rule from Phase 2).

### Requirement 5: Dry-run / skip-enqueue flag
**User Story:** As a developer, I want to run the crawl without touching Redis, so that I can debug crawling and task generation without a running queue.

#### Acceptance Criteria
1. THE master SHALL provide a CLI flag that skips the enqueue step (crawl-only / dry run).
2. WHEN the skip-enqueue flag is set, THEN THE master SHALL run the crawl and log the tasks/summary but SHALL NOT connect to or push anything onto Redis.
3. WHEN the skip-enqueue flag is set, THEN THE master SHALL exit based on the crawl outcome only (Phase 2 rule), independent of any queue state.

### Requirement 6: Enqueue configuration via CLI
**User Story:** As an operator, I want to configure the queue connection and retry behavior from the command line, so that I can point the master at a Redis instance and tune reliability without editing code.

#### Acceptance Criteria
1. THE master SHALL reuse the Phase 1 shared connection flags (Redis host, port, queue name) and their environment-variable defaults.
2. THE master SHALL provide flags to set the maximum enqueue attempts and the retry base delay, with documented defaults.
3. WHEN `--help` is passed, THEN THE entry point SHALL print usage for all supported flags (crawler and enqueue) and exit with status 0.
4. WHEN an unknown or invalid flag is passed, THEN THE entry point SHALL print an error and exit with a non-zero status.

### Requirement 7: Logging and per-run enqueue summary
**User Story:** As an operator, I want structured logs and a summary of enqueue results, so that I can confirm what was scheduled and diagnose failures.

#### Acceptance Criteria
1. THE master SHALL use the Phase 1 logging setup (`common/logging_setup.py`) with the `master` component identifier.
2. WHEN a task is enqueued successfully, THEN THE master SHALL log it at an appropriate level (including whether it required retries).
3. WHEN a task fails persistently, THEN THE master SHALL log the failure at error level with the task's `link` and the cause.
4. WHEN the run finishes, THEN THE master SHALL log an enqueue summary with the counts of tasks enqueued and tasks failed.

### Requirement 8: Tests
**User Story:** As a developer, I want offline tests for enqueueing and retry, so that Phase 3's functional output is verifiable without a live Redis server.

#### Acceptance Criteria
1. THE repository SHALL include tests under `tests/` that use a fake/in-memory Redis (e.g. `fakeredis`) so the suite runs without a live server.
2. THE tests SHALL assert that all crawled tasks are pushed onto the queue and that each dequeued payload is a valid Phase 1 message with the expected `link` and `disk_path`.
3. THE tests SHALL assert FIFO order is preserved: tasks come back in the order the crawler produced them.
4. THE tests SHALL simulate a transient enqueue failure that succeeds on a later attempt and assert the task ends up enqueued and counted as a retried success.
5. THE tests SHALL simulate a persistent enqueue failure and assert the task is counted as failed, the run continues for other tasks, and the process exit status is non-zero.
6. THE tests SHALL assert that the skip-enqueue flag performs no Redis operations.
7. THE tests SHALL run with `pytest` and SHALL NOT require network access or a live Redis.
