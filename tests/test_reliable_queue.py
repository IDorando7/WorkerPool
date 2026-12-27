"""Property and example tests for the reliable-queue helpers (common/queue.py).

Covers the ``claim``/``acknowledge``/``peek_inprogress`` flow added in Phase 5,
using an in-memory ``fakeredis`` client (the shared ``fake_client`` fixture,
``decode_responses=True``) so the suite runs offline with no live Redis.

Maps to the design's correctness properties for the reliable queue.

Validates: Requirements 3.1, 4.1, 10.4
"""

from __future__ import annotations

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from common.messages import serialize
from common.queue import acknowledge, claim, enqueue, peek_inprogress

QUEUE_NAME = "jobs"
INPROGRESS_NAME = "jobs:inprogress:test-worker"


def _nonempty_text() -> st.SearchStrategy[str]:
    """Non-empty printable text, suitable for ``link``/``disk_path`` fields."""
    return st.text(
        alphabet=st.characters(min_codepoint=33, max_codepoint=126),
        min_size=1,
        max_size=40,
    )


def _valid_jobs() -> st.SearchStrategy[dict]:
    """Valid task messages: JSON objects with non-empty ``link``/``disk_path``."""
    return st.fixed_dictionaries(
        {"link": _nonempty_text(), "disk_path": _nonempty_text()}
    )


@settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(job=_valid_jobs(), extras=st.lists(_valid_jobs(), max_size=5))
def test_claim_then_acknowledge_round_trips_to_empty(fake_client, job, extras):
    """Property 3: claim + acknowledge empties in-progress, leaves rest intact.

    The claimed job is enqueued first so that ``BRPOPLPUSH`` (which pops the
    tail) claims it; the ``extras`` are enqueued afterwards and must remain
    untouched on the main queue in their original FIFO order.

    Validates: Requirements 3.1, 4.1, 10.4
    """
    # The shared ``fake_client`` fixture is function-scoped and therefore not
    # reset between Hypothesis examples; deleting the keys here makes each
    # example start from a clean queue, which is why the function-scoped-fixture
    # health check is suppressed above.
    fake_client.delete(QUEUE_NAME, INPROGRESS_NAME)

    # The target job is enqueued first -> it sits at the tail -> claimed first.
    enqueue(fake_client, QUEUE_NAME, job)
    for extra in extras:
        enqueue(fake_client, QUEUE_NAME, extra)

    # Snapshot the remaining-queue contents expected after the claim: the
    # extras in FIFO (enqueue) order. LPUSH puts newest at the head, so the
    # stored list head->tail is [last_extra, ..., first_extra]; after the tail
    # (job) is claimed, that is exactly what should remain.
    expected_remaining = [serialize(extra) for extra in reversed(extras)]

    payload = claim(fake_client, QUEUE_NAME, INPROGRESS_NAME, timeout=1)

    # The claimed payload is the target job, now parked on the in-progress list.
    assert payload == serialize(job)
    assert peek_inprogress(fake_client, INPROGRESS_NAME) == [serialize(job)]

    removed = acknowledge(fake_client, INPROGRESS_NAME, payload)

    # Exactly one element removed, in-progress list now empty.
    assert removed == 1
    assert peek_inprogress(fake_client, INPROGRESS_NAME) == []

    # The rest of the main queue is unchanged.
    assert fake_client.lrange(QUEUE_NAME, 0, -1) == expected_remaining


@settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(job=_valid_jobs())
def test_unacknowledged_claim_is_never_lost(fake_client, job):
    """Property 4: a claimed-but-unacknowledged job stays on the in-progress list.

    After ``claim`` moves a job to the in-progress list, skipping
    ``acknowledge`` (as a crash mid-download would) must leave the payload
    parked there so it can be recovered later. The job is never dropped.

    Validates: Requirements 4.3, 4.4, 10.6
    """
    # The shared ``fake_client`` fixture is function-scoped and therefore not
    # reset between Hypothesis examples; deleting the keys here makes each
    # example start from a clean queue, which is why the function-scoped-fixture
    # health check is suppressed above.
    fake_client.delete(QUEUE_NAME, INPROGRESS_NAME)

    enqueue(fake_client, QUEUE_NAME, job)

    payload = claim(fake_client, QUEUE_NAME, INPROGRESS_NAME, timeout=1)

    # The claimed payload is the target job.
    assert payload == serialize(job)

    # No acknowledge is issued (simulating a crash before the terminal step):
    # the payload must still be on the in-progress list, so the job is not lost.
    assert peek_inprogress(fake_client, INPROGRESS_NAME) == [serialize(job)]

    # The main queue has given up the job (it now lives only on in-progress).
    assert fake_client.lrange(QUEUE_NAME, 0, -1) == []


def test_claim_on_empty_queue_returns_none_and_leaves_inprogress_unchanged(
    fake_client,
):
    """Example: claiming an empty queue times out to ``None``, no side effects.

    With nothing enqueued, ``BRPOPLPUSH`` blocks for ``timeout`` seconds and
    then returns ``None``; a small timeout keeps the test fast offline. The
    in-progress list must stay exactly as it was (here, empty).

    Validates: Requirements 3.1, 3.3
    """
    fake_client.delete(QUEUE_NAME, INPROGRESS_NAME)

    before = peek_inprogress(fake_client, INPROGRESS_NAME)

    payload = claim(fake_client, QUEUE_NAME, INPROGRESS_NAME, timeout=1)

    # Empty-queue timeout yields no payload and touches nothing.
    assert payload is None
    assert peek_inprogress(fake_client, INPROGRESS_NAME) == before == []


def test_claim_order_matches_enqueue_fifo_order(fake_client):
    """Example: claims come out in the same order jobs were enqueued (FIFO).

    ``enqueue`` uses ``LPUSH`` (newest at the head) and ``claim`` uses
    ``BRPOPLPUSH`` from the tail, so the first job enqueued is the first job
    claimed. Each claimed payload is acknowledged before the next claim so the
    in-progress list never accumulates and order is unambiguous.

    Validates: Requirements 3.1, 3.3
    """
    fake_client.delete(QUEUE_NAME, INPROGRESS_NAME)

    jobs = [
        {"link": "http://a.example", "disk_path": "downloads/a.html"},
        {"link": "http://b.example", "disk_path": "downloads/b.html"},
        {"link": "http://c.example", "disk_path": "downloads/c.html"},
    ]
    for job in jobs:
        enqueue(fake_client, QUEUE_NAME, job)

    claimed: list[str] = []
    for _ in jobs:
        payload = claim(fake_client, QUEUE_NAME, INPROGRESS_NAME, timeout=1)
        assert payload is not None
        # Acknowledge each job before the next claim so the in-progress list
        # holds at most one payload at a time.
        assert acknowledge(fake_client, INPROGRESS_NAME, payload) == 1
        claimed.append(payload)

    # Claim order equals enqueue order (FIFO).
    assert claimed == [serialize(job) for job in jobs]

    # Both lists are fully drained after the round trip.
    assert peek_inprogress(fake_client, INPROGRESS_NAME) == []
    assert fake_client.lrange(QUEUE_NAME, 0, -1) == []
