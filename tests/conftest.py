"""Shared pytest fixtures for the WorkerPool test suite."""

import fakeredis
import pytest


@pytest.fixture
def fake_client():
    """Return a fresh in-memory Redis client per test.

    ``decode_responses=True`` mirrors the production client built by
    ``common.queue.create_client`` so tests exercise the same ``str`` payloads.
    """
    return fakeredis.FakeStrictRedis(decode_responses=True)
