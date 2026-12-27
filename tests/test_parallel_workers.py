"""Competing-consumers property test for Phase 5 (worker/__main__.py).

Exercises two workers with distinct worker ids draining one shared main queue,
asserting exactly-once delivery: every preloaded job reaches a terminal outcome
exactly once across both workers, none duplicated and none lost, and both
per-worker in-progress lists end empty.

Runs fully offline: an in-memory ``fakeredis`` client (the shared
``fake_client`` fixture), a mocked ``http_get`` that records the links it would
download, a patched ``save_content`` so no files are written, and a no-op
``sleep`` so no real backoff delay is incurred.

Maps to design Property 6 (exactly-once delivery across competing consumers).

Validates: Requirements 7.1, 7.2, 7.3, 10.8
"""

from __future__ import annotations

import logging

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import worker.download as download_mod
from common.messages import parse_message, serialize
from common.queue import enqueue, peek_inprogress
from worker.config import WorkerConfig, inprogress_name
from worker.__main__ import run_loop

QUEUE_NAME = "jobs"
LOG = logging.getLogger("worker.test.parallel")


class _OkResponse:
    """Minimal ``requests.Response`` stand-in for a successful (2xx) GET."""

    def __init__(self) -> None:
        self.status_code = 200
        self.content = b"<html>ok</html>"


def _worker_config(worker_id: str) -> WorkerConfig:
    """Build a worker config sharing ``QUEUE_NAME`` with a distinct worker id.

    A short ``dequeue_timeout`` keeps the (bounded) loop fast offline, and the
    distinct ``worker_id`` gives each worker its own in-progress list name.
    """
    return WorkerConfig(
        queue_name=QUEUE_NAME,
        dequeue_timeout=1,
        max_attempts=1,
        retry_base_delay=0.0,
        worker_id=worker_id,
    )


def _drain_until_empty(client, config, log, *, http_get, max_iterations):
    """Return a bounded ``should_continue`` that stops once the queue is empty.

    The loop also stops after ``max_iterations`` claims as a hard guard, so a
    test can never hang even if an assumption about draining is wrong. Because
    ``run_loop`` claims one job per iteration, letting it run while the main
    queue is non-empty (plus one trailing empty-claim) drains the queue.
    """
    remaining = [max_iterations]

    def should_continue() -> bool:
        if remaining[0] <= 0:
            return False
        remaining[0] -= 1
        # Stop once nothing is left to claim on the shared main queue.
        return client.llen(QUEUE_NAME) > 0

    return should_continue


def _nonempty_text() -> st.SearchStrategy[str]:
    """Non-empty printable text for ``link``/``disk_path`` fields."""
    return st.text(
        alphabet=st.characters(min_codepoint=33, max_codepoint=126),
        min_size=1,
        max_size=40,
    )


def _distinct_jobs() -> st.SearchStrategy[list[dict]]:
    """A list of valid jobs with distinct links (so each payload is unique)."""
    return st.lists(
        st.builds(
            lambda link, path: {"link": link, "disk_path": path},
            _nonempty_text(),
            _nonempty_text(),
        ),
        min_size=1,
        max_size=12,
        unique_by=lambda job: job["link"],
    )


@settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(jobs=_distinct_jobs())
def test_two_workers_deliver_each_job_exactly_once(fake_client, jobs, monkeypatch):
    """Property 6: two competing workers deliver every job exactly once.

    All ``jobs`` are preloaded on one shared main queue; two workers with
    distinct worker ids (hence distinct in-progress lists) drain it with bounded
    loops, a mocked getter that records each downloaded link, a patched
    ``save_content`` (no files written), and a no-op ``sleep``. The multiset of
    links reaching a terminal outcome across both workers must equal the input
    set exactly -- each once, none duplicated, none lost -- and both in-progress
    lists must end empty.

    Validates: Requirements 7.1, 7.2, 7.3, 10.8
    """
    # The shared ``fake_client`` fixture is function-scoped and not reset
    # between Hypothesis examples; clearing every key this example touches makes
    # each example start clean, which is why the function-scoped-fixture health
    # check is suppressed above.
    config_a = _worker_config("worker-a")
    config_b = _worker_config("worker-b")
    fake_client.delete(
        QUEUE_NAME, inprogress_name(config_a), inprogress_name(config_b)
    )

    for job in jobs:
        enqueue(fake_client, QUEUE_NAME, job)

    # Record the link of every job each worker downloads. A patched
    # ``save_content`` keeps the suite offline (no files persist) and the
    # mocked getter records terminal deliveries without touching the network.
    downloaded: list[str] = []

    def http_get(url: str, timeout: float) -> _OkResponse:
        downloaded.append(url)
        return _OkResponse()

    monkeypatch.setattr(
        download_mod, "save_content", lambda disk_path, content: None
    )

    no_sleep = lambda _delay: None
    # A guard larger than the job count: enough iterations for either worker to
    # drain the whole queue, but still bounded so the loop always terminates.
    guard = len(jobs) + 5

    # Two competing consumers alternate, each claiming at most one job per pass,
    # until the shared main queue is empty. Interleaving the passes mimics two
    # worker processes racing for the same queue.
    while fake_client.llen(QUEUE_NAME) > 0:
        for config in (config_a, config_b):
            if fake_client.llen(QUEUE_NAME) == 0:
                break
            run_loop(
                fake_client,
                config,
                LOG,
                should_continue=_drain_until_empty(
                    fake_client,
                    config,
                    LOG,
                    http_get=http_get,
                    max_iterations=1,
                ),
                http_get=http_get,
                sleep=no_sleep,
            )

    # Exactly-once: the multiset of downloaded links equals the input links.
    expected_links = sorted(job["link"] for job in jobs)
    assert sorted(downloaded) == expected_links
    # No duplicates: each link appears exactly once.
    assert len(downloaded) == len(set(downloaded)) == len(jobs)

    # Both per-worker in-progress lists are empty: every claim was acknowledged.
    assert peek_inprogress(fake_client, inprogress_name(config_a)) == []
    assert peek_inprogress(fake_client, inprogress_name(config_b)) == []

    # The shared main queue is fully drained (nothing left, nothing lost).
    assert fake_client.lrange(QUEUE_NAME, 0, -1) == []

    # Sanity: the recorded links round-trip through the message schema, i.e.
    # every preloaded payload was a well-formed job that was actually handled.
    assert {parse_message(serialize(job))["link"] for job in jobs} == set(
        downloaded
    )
