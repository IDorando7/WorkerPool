"""Tests for the retry helper and batch enqueue (master/enqueue.py).

Uses an in-memory ``fakeredis`` client and an injected no-op ``sleep`` so the
suite runs offline, with no live Redis and no real backoff delay. Covers the
``with_retry`` attempt/backoff loop and ``enqueue_tasks`` over a task list
(FIFO push, retried success, persistent failure).

Validates: Requirements 8.1, 8.2, 8.3, 8.4, 8.5, 8.7, 3.2, 3.3, 3.5, 4.2
"""

import logging

import pytest
import redis

from common.messages import build_message
from common.queue import dequeue
from master.enqueue import (
    EnqueueError,
    EnqueueReport,
    RetryPolicy,
    enqueue_tasks,
    with_retry,
)

LOG = logging.getLogger("test_enqueue")


class RecordingSleep:
    """A no-op sleep that records the delays requested, so tests can assert
    the backoff schedule without waiting."""

    def __init__(self):
        self.delays: list[float] = []

    def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def make_tasks(n: int) -> list[dict]:
    """Return ``n`` valid Phase 1 task messages with distinct links/paths."""
    return [
        build_message(f"https://site{i}.example", f"downloads/site{i}.html")
        for i in range(n)
    ]


# --- with_retry -----------------------------------------------------------


def test_with_retry_first_try_success_returns_one_attempt_and_never_sleeps():
    sleep = RecordingSleep()
    policy = RetryPolicy(max_attempts=3, base_delay=0.5)

    result, attempts = with_retry(lambda: "ok", policy, sleep=sleep)

    assert result == "ok"
    assert attempts == 1
    assert sleep.delays == []


def test_with_retry_succeeds_on_third_attempt_records_backoff_schedule():
    sleep = RecordingSleep()
    base = 0.5
    policy = RetryPolicy(max_attempts=3, base_delay=base)
    calls = {"n": 0}

    def operation():
        calls["n"] += 1
        if calls["n"] < 3:
            raise redis.RedisError("transient")
        return "ok"

    result, attempts = with_retry(operation, policy, sleep=sleep)

    assert result == "ok"
    assert attempts == 3
    # Delays before the 1st and 2nd retry: base, then 2*base.
    assert sleep.delays == [base, 2 * base]


def test_with_retry_all_fail_raises_after_exactly_max_attempts():
    sleep = RecordingSleep()
    policy = RetryPolicy(max_attempts=3, base_delay=0.5)
    calls = {"n": 0}

    def operation():
        calls["n"] += 1
        raise redis.RedisError("always")

    with pytest.raises(EnqueueError) as excinfo:
        with_retry(operation, policy, sleep=sleep)

    assert calls["n"] == 3
    # No sleep after the final attempt.
    assert len(sleep.delays) == 2
    assert isinstance(excinfo.value.__cause__, redis.RedisError)


def test_with_retry_max_attempts_one_calls_once_without_sleep():
    sleep = RecordingSleep()
    policy = RetryPolicy(max_attempts=1, base_delay=0.5)
    calls = {"n": 0}

    def operation():
        calls["n"] += 1
        raise redis.RedisError("boom")

    with pytest.raises(EnqueueError):
        with_retry(operation, policy, sleep=sleep)

    assert calls["n"] == 1
    assert sleep.delays == []


def test_with_retry_does_not_retry_non_transient_error():
    sleep = RecordingSleep()
    policy = RetryPolicy(max_attempts=3, base_delay=0.5)
    calls = {"n": 0}

    def operation():
        calls["n"] += 1
        raise ValueError("bug, not transient")

    with pytest.raises(ValueError):
        with_retry(operation, policy, sleep=sleep)

    assert calls["n"] == 1
    assert sleep.delays == []


# --- enqueue_tasks --------------------------------------------------------


def test_enqueue_tasks_pushes_all_in_fifo_order(fake_client):
    sleep = RecordingSleep()
    policy = RetryPolicy(max_attempts=3, base_delay=0.5)
    tasks = make_tasks(3)

    report = enqueue_tasks(fake_client, "jobs", tasks, policy, LOG, sleep=sleep)

    assert report.enqueued == 3
    assert report.failed == 0
    assert report.retried == 0
    assert report.all_ok is True
    assert report.total == 3
    # Dequeuing returns valid Phase 1 messages in the crawler's FIFO order.
    for task in tasks:
        assert dequeue(fake_client, "jobs", timeout=1) == task


class FlakyClient:
    """Wraps a fakeredis client, failing ``lpush`` transiently a fixed number
    of times for a chosen link before delegating to the real client."""

    def __init__(self, real, fail_link: str, fail_times: int):
        self._real = real
        self._fail_link = fail_link
        self._fail_times = fail_times
        self._seen = 0

    def lpush(self, queue_name: str, payload: str):
        if self._fail_link in payload and self._seen < self._fail_times:
            self._seen += 1
            raise redis.RedisError("transient lpush failure")
        return self._real.lpush(queue_name, payload)


def test_enqueue_tasks_counts_transient_retry_as_retried_and_enqueued(fake_client):
    sleep = RecordingSleep()
    policy = RetryPolicy(max_attempts=3, base_delay=0.5)
    tasks = make_tasks(3)
    flaky_link = tasks[1]["link"]
    # Fail that one task max_attempts - 1 times, then let it succeed.
    client = FlakyClient(fake_client, flaky_link, fail_times=policy.max_attempts - 1)

    report = enqueue_tasks(client, "jobs", tasks, policy, LOG, sleep=sleep)

    assert report.enqueued == 3
    assert report.failed == 0
    assert report.retried == 1
    assert report.all_ok is True
    # Every task, including the retried one, is on the queue.
    dequeued = [dequeue(fake_client, "jobs", timeout=1) for _ in tasks]
    assert dequeued == tasks


class AlwaysFailLink:
    """Wraps a fakeredis client, always failing ``lpush`` for one link."""

    def __init__(self, real, fail_link: str):
        self._real = real
        self._fail_link = fail_link

    def lpush(self, queue_name: str, payload: str):
        if self._fail_link in payload:
            raise redis.RedisError("persistent lpush failure")
        return self._real.lpush(queue_name, payload)


def test_enqueue_tasks_persistent_failure_counts_failed_and_continues(fake_client):
    sleep = RecordingSleep()
    policy = RetryPolicy(max_attempts=3, base_delay=0.5)
    tasks = make_tasks(3)
    bad_link = tasks[1]["link"]
    client = AlwaysFailLink(fake_client, bad_link)

    report = enqueue_tasks(client, "jobs", tasks, policy, LOG, sleep=sleep)

    assert report.failed == 1
    assert report.enqueued == 2
    assert report.all_ok is False
    assert report.total == 3
    # The other two tasks still made it onto the queue (order preserved).
    good = [t for t in tasks if t["link"] != bad_link]
    dequeued = [dequeue(fake_client, "jobs", timeout=1) for _ in good]
    assert dequeued == good
