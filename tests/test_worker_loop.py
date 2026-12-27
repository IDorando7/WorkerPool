"""Loop and end-to-end tests for the worker (worker/__main__.py).

These tests drive the consumption loop (:func:`worker.run_loop`) and the entry
point (:func:`worker.main`) against an in-memory ``fakeredis`` queue, a mocked
HTTP getter, and a bounded ``should_continue`` predicate, so the suite runs
offline, fast, and terminating: no network, no live Redis, and no infinite loop.

Covered: N valid jobs are all downloaded and written under ``tmp_path``; a
malformed payload is logged and skipped while a following valid job still
processes; a job whose getter fails (bad status or exception) is logged and
skipped while a following valid job still processes; ``main`` returns non-zero
and performs no dequeue when the connection cannot be validated; an empty queue
times out, logs, and writes nothing.

Validates: Requirements 9.1, 9.2, 9.6, 9.7, 9.8, 1.2, 2.3, 2.4, 5.3
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
import redis
import requests

import worker.__main__ as worker_main
from common.messages import build_message
from common.queue import enqueue
from worker.__main__ import main, run_loop
from worker.config import WorkerConfig

QUEUE = "workerpool:jobs"


# --- test doubles ---------------------------------------------------------


class FakeResponse:
    """A minimal stand-in for ``requests.Response`` carrying status and body."""

    def __init__(self, status_code: int, content: bytes = b"<html>ok</html>"):
        self.status_code = status_code
        self.content = content


class StatusMapGetter:
    """A mocked ``http_get`` returning a response chosen by URL.

    ``responses`` maps a URL to either a :class:`FakeResponse` or an exception
    instance to raise, so a single getter can serve several jobs with mixed
    outcomes. An unmapped URL yields a default 200 response.
    """

    def __init__(self, responses: dict[str, object]):
        self._responses = responses
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float) -> FakeResponse:
        self.calls.append((url, timeout))
        outcome = self._responses.get(url, FakeResponse(200))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class BoundedContinue:
    """A ``should_continue`` predicate that is True for the first N calls."""

    def __init__(self, n: int):
        self._remaining = n

    def __call__(self) -> bool:
        if self._remaining <= 0:
            return False
        self._remaining -= 1
        return True


class SpyClient:
    """A fake client that records whether ``brpop`` (dequeue) was ever called.

    ``ping`` raises ``redis.RedisError`` so ``validate_connection`` fails,
    letting a test assert the loop never ran (no dequeue after a failed PING).
    """

    def __init__(self):
        self.brpop_calls = 0

    def ping(self) -> bool:
        raise redis.RedisError("no server")

    def brpop(self, queue_name: str, timeout: int = 5):
        self.brpop_calls += 1
        return None


def make_config(**overrides) -> WorkerConfig:
    """Build a worker config with a short dequeue timeout for fast tests."""
    base = dict(queue_name=QUEUE, dequeue_timeout=1, http_timeout=5.0)
    base.update(overrides)
    return WorkerConfig(**base)


def job_for(tmp_path, name: str) -> dict:
    """Return a valid Phase 1 job writing under ``tmp_path``."""
    return build_message(
        f"https://example.com/{name}",
        str(tmp_path / "downloads" / f"{name}.html"),
    )


# --- N valid jobs all downloaded -----------------------------------------


def test_run_loop_processes_all_valid_jobs(tmp_path, fake_client):
    n = 4
    jobs = [job_for(tmp_path, f"page{i}") for i in range(n)]
    for job in jobs:
        enqueue(fake_client, QUEUE, job)

    getter = StatusMapGetter({})  # every URL -> default 200
    run_loop(
        fake_client,
        make_config(),
        logging.getLogger("test"),
        should_continue=BoundedContinue(n),
        http_get=getter,
    )

    for job in jobs:
        assert Path(job["disk_path"]).read_bytes() == b"<html>ok</html>"
    assert len(getter.calls) == n


# --- malformed payload skipped, following valid job still processed -------


def test_run_loop_skips_malformed_then_processes_valid(tmp_path, fake_client, caplog):
    valid = job_for(tmp_path, "good")
    # Push the valid job first (left), then the malformed payload; BRPOP pops
    # from the right, so the malformed one is dequeued first and skipped.
    enqueue(fake_client, QUEUE, valid)
    fake_client.lpush(QUEUE, "{not valid json")

    getter = StatusMapGetter({})
    with caplog.at_level(logging.ERROR):
        run_loop(
            fake_client,
            make_config(),
            logging.getLogger("test"),
            should_continue=BoundedContinue(2),
            http_get=getter,
        )

    assert Path(valid["disk_path"]).read_bytes() == b"<html>ok</html>"
    assert any("malformed" in r.message.lower() for r in caplog.records)
    assert getter.calls == [(valid["link"], 5.0)]


# --- failing getter skipped, following valid job still processed ----------


@pytest.mark.parametrize("failure_kind", ["bad-status", "network-error"])
def test_run_loop_skips_failing_job_then_processes_valid(
    tmp_path, fake_client, caplog, failure_kind
):
    # A failing job is either a non-2xx HTTP status or a raised network error.
    if failure_kind == "bad-status":
        outcome: object = FakeResponse(404)
    else:
        outcome = requests.ConnectionError("refused")

    bad = job_for(tmp_path, "bad")
    good = job_for(tmp_path, "good")
    # Push good first (left), bad second; bad is dequeued first (right).
    enqueue(fake_client, QUEUE, good)
    enqueue(fake_client, QUEUE, bad)

    getter = StatusMapGetter({bad["link"]: outcome})
    with caplog.at_level(logging.ERROR):
        run_loop(
            fake_client,
            make_config(),
            logging.getLogger("test"),
            should_continue=BoundedContinue(2),
            http_get=getter,
        )

    # The bad job wrote nothing; the following good job was still processed.
    assert not Path(bad["disk_path"]).exists()
    assert Path(good["disk_path"]).read_bytes() == b"<html>ok</html>"
    assert any("permanently failed" in r.message.lower() for r in caplog.records)


# --- main fails fast on a bad connection, never dequeues ------------------


def test_main_returns_nonzero_and_never_dequeues_on_bad_connection(monkeypatch):
    spy = SpyClient()
    monkeypatch.setattr(worker_main, "create_client", lambda config: spy)

    code = main(["--queue-name", QUEUE, "--dequeue-timeout", "1"])

    assert code != 0
    assert spy.brpop_calls == 0


# --- empty queue: times out, logs, writes nothing -------------------------


def test_run_loop_empty_queue_logs_and_writes_nothing(tmp_path, fake_client, caplog):
    getter = StatusMapGetter({})
    with caplog.at_level(logging.INFO):
        run_loop(
            fake_client,
            make_config(),
            logging.getLogger("test"),
            should_continue=BoundedContinue(2),
            http_get=getter,
        )

    # No job was dequeued, so the getter was never called and nothing was saved.
    assert getter.calls == []
    assert not (tmp_path / "downloads").exists()
    assert any("empty" in r.message.lower() for r in caplog.records)
