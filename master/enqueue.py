"""Retry helper and batch enqueue for the master scheduler.

After the Phase 2 crawl produces task messages, the master pushes each one onto
the Redis queue with :func:`common.queue.enqueue`. Transient Redis errors are
retried with exponential backoff by :func:`with_retry`, and
:func:`enqueue_tasks` drives that helper over a whole task list, skipping and
logging any task that fails every attempt so the batch is never aborted.

The ``sleep`` dependency is injectable so tests run with no real delay, and the
retry loop has no Redis knowledge beyond the default ``retry_on`` tuple, which
tests can override.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

import redis

from common.queue import enqueue

T = TypeVar("T")


@dataclass(frozen=True)
class RetryPolicy:
    """How many times to try each enqueue and how long to back off.

    :ivar max_attempts: total tries per task; ``1`` means no retry. Default 3.
    :ivar base_delay: seconds; the delay before retry ``k`` is
        ``base_delay * 2**(k-1)`` (k starting at 1). Default 0.5.
    """

    max_attempts: int
    base_delay: float


@dataclass
class EnqueueReport:
    """Per-run counts of enqueue outcomes.

    :ivar enqueued: tasks pushed successfully (with or without retries).
    :ivar failed: tasks that failed every attempt.
    :ivar retried: tasks that succeeded only after at least one retry.
    """

    enqueued: int = 0
    failed: int = 0
    retried: int = 0

    @property
    def total(self) -> int:
        """Number of tasks attempted (``enqueued + failed``)."""
        return self.enqueued + self.failed

    @property
    def all_ok(self) -> bool:
        """True when no task failed persistently (``failed == 0``)."""
        return self.failed == 0


class EnqueueError(Exception):
    """Raised by :func:`with_retry` when every attempt fails.

    The original last cause is chained via ``raise ... from`` so callers can
    inspect it through ``__cause__``.
    """


def with_retry(
    operation: Callable[[], T],
    policy: RetryPolicy,
    *,
    sleep: Callable[[float], None] = time.sleep,
    retry_on: tuple[type[BaseException], ...] = (redis.RedisError,),
) -> tuple[T, int]:
    """Call ``operation`` retrying on ``retry_on`` up to ``max_attempts`` times.

    Returns ``(result, attempts_used)`` on success, where ``attempts_used`` is
    in ``1..policy.max_attempts``. Before the k-th retry (k starting at 1) the
    helper sleeps ``policy.base_delay * 2**(k-1)`` seconds using ``sleep``; it
    never sleeps after the final attempt. When ``max_attempts == 1`` the
    operation is called exactly once with no sleep. If every attempt raises an
    exception in ``retry_on``, the last error is re-raised wrapped in
    :class:`EnqueueError`. Exceptions not in ``retry_on`` propagate immediately.
    """
    last_error: BaseException | None = None
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return operation(), attempt
        except retry_on as exc:
            last_error = exc
            if attempt < policy.max_attempts:
                sleep(policy.base_delay * 2 ** (attempt - 1))
    raise EnqueueError(
        f"operation failed after {policy.max_attempts} attempt(s)"
    ) from last_error


def enqueue_tasks(
    client: redis.Redis,
    queue_name: str,
    tasks: list[dict],
    policy: RetryPolicy,
    log: logging.Logger,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> EnqueueReport:
    """Enqueue every task with per-task retry, skipping persistent failures.

    For each task, :func:`with_retry` wraps
    ``enqueue(client, queue_name, task)``. On success the task is counted as
    ``enqueued`` (and also ``retried`` when it needed more than one attempt) and
    logged. On :class:`EnqueueError` the task is counted as ``failed``, logged
    at error level with its ``link`` and the underlying cause, and the batch
    continues with the remaining tasks. Returns the :class:`EnqueueReport`.
    """
    report = EnqueueReport()
    for task in tasks:
        try:
            _result, attempts_used = with_retry(
                lambda task=task: enqueue(client, queue_name, task),
                policy,
                sleep=sleep,
            )
        except EnqueueError as exc:
            report.failed += 1
            log.error(
                "Failed to enqueue %s after %d attempt(s): %s",
                task["link"],
                policy.max_attempts,
                exc.__cause__,
            )
            continue
        report.enqueued += 1
        if attempts_used > 1:
            report.retried += 1
            log.info(
                "Enqueued %s after %d attempt(s)", task["link"], attempts_used
            )
        else:
            log.info("Enqueued %s", task["link"])
    return report
