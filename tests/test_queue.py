"""Tests for the Redis queue wrapper (common/queue.py).

Uses an in-memory ``fakeredis`` client so the suite runs with no live Redis
server. Covers enqueue/dequeue round-trip integrity, FIFO ordering, the
empty-queue timeout, and malformed-payload handling.

Validates: Requirements 8.1, 8.2, 8.3, 8.4, 8.5, 5.3, 5.4, 5.5, 5.6
"""

import pytest

from common.messages import MessageValidationError, build_message
from common.queue import dequeue, enqueue


def test_enqueue_dequeue_round_trip_is_equal(fake_client):
    msg = build_message("https://example.com", "downloads/example.com/index.html")
    enqueue(fake_client, "jobs", msg)
    assert dequeue(fake_client, "jobs", timeout=1) == msg


def test_dequeue_returns_jobs_in_fifo_order(fake_client):
    first = build_message("https://a.example", "downloads/a.html")
    second = build_message("https://b.example", "downloads/b.html")
    third = build_message("https://c.example", "downloads/c.html")

    enqueue(fake_client, "jobs", first)
    enqueue(fake_client, "jobs", second)
    enqueue(fake_client, "jobs", third)

    assert dequeue(fake_client, "jobs", timeout=1) == first
    assert dequeue(fake_client, "jobs", timeout=1) == second
    assert dequeue(fake_client, "jobs", timeout=1) == third


def test_dequeue_empty_queue_returns_none(fake_client):
    assert dequeue(fake_client, "jobs", timeout=1) is None


def test_dequeue_malformed_payload_raises_validation_error(fake_client):
    # Inject a payload directly on the right end that dequeue will pop first.
    fake_client.lpush("jobs", "{not valid json")
    with pytest.raises(MessageValidationError):
        dequeue(fake_client, "jobs", timeout=1)


def test_dequeue_missing_required_field_raises_validation_error(fake_client):
    import json

    fake_client.lpush("jobs", json.dumps({"link": "https://example.com"}))
    with pytest.raises(MessageValidationError):
        dequeue(fake_client, "jobs", timeout=1)
