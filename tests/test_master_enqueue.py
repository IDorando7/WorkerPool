"""End-to-end tests for the master crawl-then-enqueue run (``master.main``).

These tests drive ``main`` through the real crawl against the saved
``tests/fixtures/romania.html`` fixture (``--source local``), with the Redis
client factory patched so no live server is touched. A working fake uses the
in-memory ``fakeredis`` client; a failing fake makes every push raise a
``redis`` error so the persistent-failure exit rule is exercised. No network
and no live Redis are involved.

Validates: Requirements 5.2, 5.3, 2.1, 4.3, 8.6, 8.7
"""

from __future__ import annotations

from pathlib import Path

import fakeredis
import redis

import master.__main__ as master_main
from common.config import DEFAULT_QUEUE_NAME
from common.messages import validate_message
from common.queue import dequeue

FIXTURES_DIR = Path(__file__).parent / "fixtures"

# The fixture is the backing page for the end-to-end crawl; it must exist and
# produce the expected 20 top links for "romania".
assert (FIXTURES_DIR / "romania.html").is_file(), "missing romania.html fixture"

EXPECTED_TASKS = 20


def _argv(*extra: str) -> list[str]:
    """Build a master invocation against the local fixture for ``romania``."""
    return [
        "--source", "local",
        "--local-dir", str(FIXTURES_DIR),
        "--country", "romania",
        *extra,
    ]


class SpyFactory:
    """Records calls to the client factory and returns a canned client.

    Stands in for ``common.queue.create_client`` so tests can both inject a
    fake client and assert whether a client was ever created (the dry-run
    purity check).
    """

    def __init__(self, client: object) -> None:
        self._client = client
        self.calls = 0

    def __call__(self, config: object) -> object:
        self.calls += 1
        return self._client


class AlwaysFailClient:
    """A client whose ``ping`` succeeds but every ``lpush`` fails.

    ``validate_connection`` (a ``PING``) passes, so the run proceeds to the
    push step, where each attempt raises ``redis.RedisError`` persistently,
    exhausting the retry budget for every task.
    """

    def ping(self) -> bool:
        return True

    def lpush(self, queue_name: str, payload: str) -> None:
        raise redis.RedisError("persistent lpush failure")


def test_no_enqueue_makes_no_redis_contact_and_exits_on_crawl_rule(monkeypatch):
    """--no-enqueue creates no client and exits on the Phase 2 crawl rule.

    A spy replaces the client factory; with ``--no-enqueue`` set it must never
    be called (no client, no PING, no push), and the exit code reflects the
    crawl outcome alone. Validates Req 5.2, 5.3.
    """
    spy = SpyFactory(fakeredis.FakeStrictRedis(decode_responses=True))
    monkeypatch.setattr(master_main, "create_client", spy)

    # Successful crawl (fixture present) -> exit 0, still no Redis contact.
    ok = master_main.main(_argv("--no-enqueue"))
    assert ok == 0
    assert spy.calls == 0

    # Failed crawl (unknown country) -> non-zero, still no Redis contact.
    fail = master_main.main(
        [
            "--source", "local",
            "--local-dir", str(FIXTURES_DIR),
            "--country", "doesnotexist",
            "--no-enqueue",
        ]
    )
    assert fail != 0
    assert spy.calls == 0


def test_enqueue_pushes_twenty_tasks_and_exits_zero(monkeypatch):
    """A working fake client enqueues all 20 crawled tasks and main exits 0.

    Every dequeued payload is a valid Phase 1 message. Validates Req 2.1, 8.6.
    """
    fake = fakeredis.FakeStrictRedis(decode_responses=True)
    monkeypatch.setattr(master_main, "create_client", lambda config: fake)

    code = master_main.main(_argv())

    assert code == 0
    assert fake.llen(DEFAULT_QUEUE_NAME) == EXPECTED_TASKS

    drained = []
    while True:
        task = dequeue(fake, DEFAULT_QUEUE_NAME, timeout=1)
        if task is None:
            break
        drained.append(task)

    assert len(drained) == EXPECTED_TASKS
    for task in drained:
        validate_message(task)
        assert task["link"]
        assert task["disk_path"]


def test_persistently_failing_client_exits_non_zero(monkeypatch):
    """A client whose pushes always fail makes main exit non-zero.

    The connection validates (PING ok) but every task fails to push and is
    counted as failed, so the run exits non-zero. ``--enqueue-retries 1`` keeps
    the run fast (one try per task, no backoff sleep) while still exercising
    the persistent-failure exit rule. Validates Req 4.3.
    """
    monkeypatch.setattr(master_main, "create_client", lambda config: AlwaysFailClient())

    code = master_main.main(_argv("--enqueue-retries", "1"))

    assert code != 0
