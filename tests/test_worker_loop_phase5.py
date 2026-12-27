"""Phase 5 loop, recovery, and malformed-handling tests (worker/__main__.py).

These tests drive the reliable Phase 5 worker (claim → retry → save →
acknowledge, with startup recovery) against an in-memory ``fakeredis`` queue, a
mocked HTTP getter, and an injected no-op ``sleep``, so the suite runs offline,
fast, and terminating: no network, no live Redis, and no real backoff delay.

This module is shared by tasks 9.1–9.4; the helpers below (a ``WorkerConfig``
builder, HTTP-getter stubs, and the malformed-payload strategy) are
self-contained and reusable so later subtasks can append without rework.

Task 9.1 (this file's first test) is Property 5 from ``design.md``: for any
payload that fails :func:`common.messages.parse_message`, handling it removes it
from the in-progress list and attempts no download.

Validates: Requirements 6.1, 6.2, 10.7
"""

from __future__ import annotations

import json
import logging

import redis
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from common.messages import MessageValidationError, parse_message
from common.queue import claim, peek_inprogress
from worker.__main__ import handle_claim, main, recover_inprogress, run_loop
from worker.config import WorkerConfig, inprogress_name

QUEUE = "workerpool:jobs"
TEST_LOG = logging.getLogger("test.phase5")


# --- shared helpers -------------------------------------------------------


def make_config(**overrides) -> WorkerConfig:
    """Build a Phase 5 worker config with fast, deterministic defaults.

    A short ``dequeue_timeout`` keeps claim-based tests quick, ``max_attempts``
    and ``retry_base_delay`` are set small, and a fixed ``worker_id`` gives a
    stable in-progress list name. Any field can be overridden per test.
    """
    base = dict(
        queue_name=QUEUE,
        dequeue_timeout=1,
        http_timeout=5.0,
        max_attempts=1,
        retry_base_delay=0.0,
        worker_id="test-worker",
    )
    base.update(overrides)
    return WorkerConfig(**base)


class FakeResponse:
    """A minimal stand-in for ``requests.Response`` carrying status and body."""

    def __init__(self, status_code: int = 200, content: bytes = b"<html>ok</html>"):
        self.status_code = status_code
        self.content = content


class RecordingGetter:
    """A mocked ``http_get`` that records each call and returns 200 by default.

    ``responses`` optionally maps a URL to a :class:`FakeResponse` or an
    exception instance to raise, so one getter can serve several jobs with mixed
    outcomes. Unmapped URLs yield a default 200 response.
    """

    def __init__(self, responses: dict[str, object] | None = None):
        self._responses = responses or {}
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float) -> FakeResponse:
        self.calls.append((url, timeout))
        outcome = self._responses.get(url, FakeResponse(200))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class ForbiddenGetter:
    """An ``http_get`` whose invocation fails the test immediately.

    Used by the malformed-payload property: a payload that cannot be parsed must
    never reach the download path, so any call here is a defect.
    """

    def __init__(self):
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float):
        self.calls.append((url, timeout))
        raise AssertionError(
            f"http_get must not be called for a malformed payload; got {url!r}"
        )


def _no_sleep(_seconds: float) -> None:
    """A no-op ``sleep`` so retries incur no real delay in tests."""


# --- malformed-payload strategy -------------------------------------------

# Values that are invalid as a ``link``/``disk_path``: wrong type or empty.
_BAD_FIELD_VALUES = st.one_of(
    st.just(""),
    st.none(),
    st.integers(),
    st.booleans(),
    st.lists(st.text(max_size=3), max_size=2),
)


@st.composite
def malformed_payloads(draw) -> str:
    """Generate payload strings that :func:`parse_message` always rejects.

    Mixes three invalid shapes: non-JSON text, a JSON object missing ``link``
    and/or ``disk_path``, and a JSON object whose required fields are present
    but empty or the wrong type. The result is guarded with ``assume`` so any
    accidentally valid draw is discarded, keeping the generated space strictly
    malformed.
    """
    kind = draw(st.integers(min_value=0, max_value=2))

    if kind == 0:
        # Non-JSON / non-object JSON text.
        payload = draw(
            st.one_of(
                st.text(max_size=20).filter(lambda s: not s.strip().startswith("{")),
                st.just("{not valid json"),
                st.just("[]"),
                st.just("null"),
                st.just("42"),
                st.just('"a string"'),
            )
        )
    else:
        obj: dict = {}
        if kind == 1:
            # Object missing one or both required fields.
            include_link = draw(st.booleans())
            include_path = draw(st.booleans())
            if include_link:
                obj["link"] = draw(st.text(min_size=1, max_size=5))
            if include_path:
                obj["disk_path"] = draw(st.text(min_size=1, max_size=5))
            # Drop any accidentally-complete-and-valid object.
            if "link" in obj and "disk_path" in obj:
                obj.pop(draw(st.sampled_from(["link", "disk_path"])))
        else:
            # Object with present-but-invalid required fields.
            obj["link"] = draw(_BAD_FIELD_VALUES)
            obj["disk_path"] = draw(_BAD_FIELD_VALUES)
        payload = json.dumps(obj)

    # Guarantee the generated payload really is malformed.
    try:
        parse_message(payload)
    except MessageValidationError:
        return payload
    # Accidentally valid: force a rejectable payload instead.
    return "{not valid json"


# --- Task 9.1 / Property 5 ------------------------------------------------


@settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(payload=malformed_payloads())
def test_malformed_payload_is_always_acknowledged(fake_client, payload):
    """Property 5: a malformed claimed payload is removed, with no download.

    Preload exactly one malformed payload on this worker's in-progress list,
    run :func:`handle_claim`, and assert the in-progress list ends empty and the
    getter was never invoked, regardless of the payload bytes.

    Validates: Requirements 6.1, 6.2, 10.7
    """
    # Reset per example: the function-scoped ``fake_client`` is reused across
    # Hypothesis examples, so start each from a clean in-progress list.
    config = make_config()
    key = inprogress_name(config)
    fake_client.delete(key)

    # Precondition sanity: the payload is genuinely unparseable.
    try:
        parse_message(payload)
    except MessageValidationError:
        pass
    else:  # pragma: no cover - strategy guarantees malformed payloads
        raise AssertionError("strategy produced a valid payload")

    fake_client.lpush(key, payload)
    getter = ForbiddenGetter()

    handle_claim(
        fake_client,
        payload,
        config,
        TEST_LOG,
        http_get=getter,
        sleep=_no_sleep,
    )

    assert peek_inprogress(fake_client, key) == []
    assert getter.calls == []


# --- Task 9.2: startup recovery ordering and acknowledge -----------------


def _bounded_steps(n: int) -> "Callable[[], bool]":
    """Return a ``should_continue`` that yields ``True`` exactly ``n`` times.

    Lets a test drive :func:`run_loop` for a fixed number of iterations and
    then stop, so the loop is bounded and terminating offline.
    """
    state = {"left": n}

    def should_continue() -> bool:
        if state["left"] <= 0:
            return False
        state["left"] -= 1
        return True

    return should_continue


def test_recovery_runs_before_claims_and_both_lists_end_empty(
    fake_client, tmp_path, caplog
):
    """Recovered in-progress job is processed first; both lists end empty.

    Preload one valid job on this worker's in-progress list and a different
    valid job on the main queue. Run :func:`recover_inprogress` (which drains
    the in-progress list), then one bounded :func:`run_loop` step (which claims
    the main-queue job). Assert the recovered job is downloaded before the
    main-queue job, each file is written to its ``tmp_path`` ``disk_path``, and
    both the in-progress list and the main queue end empty.

    Validates: Requirements 5.1, 5.2, 5.4, 9.3, 10.5
    """
    config = make_config()
    key = inprogress_name(config)

    recovered_link = "https://example.com/recovered"
    recovered_path = str(tmp_path / "recovered.html")
    queued_link = "https://example.com/queued"
    queued_path = str(tmp_path / "queued.html")

    recovered_payload = json.dumps(
        {"link": recovered_link, "disk_path": recovered_path}
    )
    queued_payload = json.dumps({"link": queued_link, "disk_path": queued_path})

    # A crash left the recovered job on the in-progress list; the queued job is
    # waiting on the main queue (LPUSH, matching the master's enqueue).
    fake_client.lpush(key, recovered_payload)
    fake_client.lpush(config.queue_name, queued_payload)

    getter = RecordingGetter(
        {
            recovered_link: FakeResponse(200, b"<html>recovered</html>"),
            queued_link: FakeResponse(200, b"<html>queued</html>"),
        }
    )

    with caplog.at_level(logging.INFO, logger=TEST_LOG.name):
        recover_inprogress(
            fake_client, config, TEST_LOG, http_get=getter, sleep=_no_sleep
        )
        run_loop(
            fake_client,
            config,
            TEST_LOG,
            should_continue=_bounded_steps(1),
            http_get=getter,
            sleep=_no_sleep,
        )

    # The recovered job is downloaded before the main-queue job.
    fetched_urls = [url for url, _timeout in getter.calls]
    assert fetched_urls == [recovered_link, queued_link]

    # Each job's content is actually written to its disk_path.
    assert (tmp_path / "recovered.html").read_bytes() == b"<html>recovered</html>"
    assert (tmp_path / "queued.html").read_bytes() == b"<html>queued</html>"

    # Both lists end empty: recovery acknowledged, claim acknowledged.
    assert peek_inprogress(fake_client, key) == []
    assert fake_client.llen(config.queue_name) == 0

    # Recovery is logged with the recovered job's link.
    assert any(
        recovered_link in record.getMessage()
        and "Recovering" in record.getMessage()
        for record in caplog.records
    )


def test_empty_inprogress_recovery_is_noop_and_claims_proceed(
    fake_client, tmp_path
):
    """An empty in-progress list makes recovery a no-op; claims still run.

    With nothing on the in-progress list, :func:`recover_inprogress` attempts no
    download, then one bounded :func:`run_loop` step claims and processes the
    sole main-queue job, writing its file and leaving both lists empty.

    Validates: Requirements 5.1, 5.4, 9.3
    """
    config = make_config()
    key = inprogress_name(config)
    assert peek_inprogress(fake_client, key) == []

    queued_link = "https://example.com/only"
    queued_path = str(tmp_path / "only.html")
    queued_payload = json.dumps({"link": queued_link, "disk_path": queued_path})
    fake_client.lpush(config.queue_name, queued_payload)

    getter = RecordingGetter(
        {queued_link: FakeResponse(200, b"<html>only</html>")}
    )

    recover_inprogress(
        fake_client, config, TEST_LOG, http_get=getter, sleep=_no_sleep
    )
    # Recovery touched nothing: no download attempted on an empty list.
    assert getter.calls == []

    run_loop(
        fake_client,
        config,
        TEST_LOG,
        should_continue=_bounded_steps(1),
        http_get=getter,
        sleep=_no_sleep,
    )

    assert [url for url, _timeout in getter.calls] == [queued_link]
    assert (tmp_path / "only.html").read_bytes() == b"<html>only</html>"
    assert peek_inprogress(fake_client, key) == []
    assert fake_client.llen(config.queue_name) == 0


# --- Task 9.3: crash-then-recover and per-job isolation ------------------


def test_claim_without_ack_survives_crash_and_is_recovered(
    fake_client, tmp_path, caplog
):
    """A claimed-but-unacknowledged job survives a crash and is not lost.

    Simulate a crash mid-download: :func:`common.queue.claim` moves one job
    from the main queue onto this worker's in-progress list, but the process
    dies before :func:`handle_claim` runs, so the job is never acknowledged.
    Assert the payload still sits on the in-progress list (claim moved it,
    nothing removed it). A fresh :func:`recover_inprogress` on the next startup
    then downloads, saves, and acknowledges it, leaving the in-progress list
    empty — the job reaches a terminal outcome with no loss.

    Validates: Requirements 4.4, 5.3, 9.4, 10.6
    """
    config = make_config()
    key = inprogress_name(config)

    link = "https://example.com/crashed"
    path = str(tmp_path / "crashed.html")
    payload = json.dumps({"link": link, "disk_path": path})
    fake_client.lpush(config.queue_name, payload)

    # Crash simulation: claim the job (it moves to the in-progress list) but
    # never call handle_claim, so it is left unacknowledged.
    claimed = claim(fake_client, config.queue_name, key, config.dequeue_timeout)
    assert claimed == payload

    # The unacknowledged job is retained on the in-progress list, not lost.
    assert peek_inprogress(fake_client, key) == [payload]
    assert fake_client.llen(config.queue_name) == 0

    # Fresh startup: recovery processes the leftover job and clears the list.
    getter = RecordingGetter({link: FakeResponse(200, b"<html>crashed</html>")})
    with caplog.at_level(logging.INFO, logger=TEST_LOG.name):
        recover_inprogress(
            fake_client, config, TEST_LOG, http_get=getter, sleep=_no_sleep
        )

    assert [url for url, _timeout in getter.calls] == [link]
    assert (tmp_path / "crashed.html").read_bytes() == b"<html>crashed</html>"
    assert peek_inprogress(fake_client, key) == []
    assert any(
        link in record.getMessage() and "Recovering" in record.getMessage()
        for record in caplog.records
    )


def test_failing_job_is_acknowledged_and_following_job_still_processed(
    fake_client, tmp_path, caplog
):
    """A job that exhausts retries is acknowledged; the next job still runs.

    Preload a failing job (its URL returns a non-2xx status, so with
    ``max_attempts=1`` the download exhausts and raises
    :class:`~worker.download.DownloadError`) ahead of a valid job on the main
    queue. Drain both with two bounded :func:`run_loop` steps. Assert the
    failing job is removed from the in-progress list (acknowledged in the
    ``finally``) and a permanent-failure log is emitted for its link, that no
    file is written for the failing job, and that the following valid job is
    still downloaded and saved — one job's failure does not block the next.

    Validates: Requirements 5.3, 8.3, 9.4
    """
    config = make_config(max_attempts=1)
    key = inprogress_name(config)

    failing_link = "https://example.com/boom"
    failing_path = str(tmp_path / "boom.html")
    good_link = "https://example.com/ok"
    good_path = str(tmp_path / "ok.html")

    failing_payload = json.dumps({"link": failing_link, "disk_path": failing_path})
    good_payload = json.dumps({"link": good_link, "disk_path": good_path})

    # Enqueue failing-then-good in master order (LPUSH): the failing job lands
    # at the tail and claim (BRPOPLPUSH) takes the tail first, so the failing
    # job is claimed first and the valid job follows it (FIFO).
    fake_client.lpush(config.queue_name, failing_payload)
    fake_client.lpush(config.queue_name, good_payload)

    getter = RecordingGetter(
        {
            failing_link: FakeResponse(500, b"server error"),
            good_link: FakeResponse(200, b"<html>ok</html>"),
        }
    )

    with caplog.at_level(logging.INFO, logger=TEST_LOG.name):
        run_loop(
            fake_client,
            config,
            TEST_LOG,
            should_continue=_bounded_steps(2),
            http_get=getter,
            sleep=_no_sleep,
        )

    # The failing job was claimed first, then the following valid job ran.
    assert [url for url, _timeout in getter.calls] == [failing_link, good_link]

    # The failing job wrote no file; the following valid job was saved.
    assert not (tmp_path / "boom.html").exists()
    assert (tmp_path / "ok.html").read_bytes() == b"<html>ok</html>"

    # Both jobs reached a terminal outcome: in-progress list and queue empty.
    assert peek_inprogress(fake_client, key) == []
    assert fake_client.llen(config.queue_name) == 0

    # A permanent-failure log names the failing link.
    assert any(
        failing_link in record.getMessage()
        and "Permanently failed" in record.getMessage()
        for record in caplog.records
    )


def test_malformed_claimed_payload_logged_removed_and_next_job_processed(
    fake_client, tmp_path, caplog
):
    """A malformed claimed payload is logged, not downloaded, and removed.

    Preload a malformed payload (missing ``disk_path``) ahead of a valid job on
    the main queue. Drain both with two bounded :func:`run_loop` steps using a
    :class:`RecordingGetter` that would fail the test if the malformed payload
    reached the download path. Assert the malformed payload triggers no
    download and is acknowledged off the in-progress list, a skip is logged, and
    the following valid job is still downloaded and saved.

    Validates: Requirements 6.3, 8.3, 9.4
    """
    config = make_config()
    key = inprogress_name(config)

    malformed_payload = json.dumps({"link": "https://example.com/bad"})
    good_link = "https://example.com/next"
    good_path = str(tmp_path / "next.html")
    good_payload = json.dumps({"link": good_link, "disk_path": good_path})

    # Confirm the payload really is malformed before relying on it.
    try:
        parse_message(malformed_payload)
    except MessageValidationError:
        pass
    else:  # pragma: no cover - fixed payload is malformed by construction
        raise AssertionError("expected a malformed payload")

    # Enqueue malformed-then-good in master order (LPUSH): the malformed
    # payload lands at the tail and claim (BRPOPLPUSH) takes the tail first, so
    # the malformed payload is claimed first and the valid job follows (FIFO).
    fake_client.lpush(config.queue_name, malformed_payload)
    fake_client.lpush(config.queue_name, good_payload)

    # The good URL is served; the malformed link is intentionally unmapped so
    # any attempt to fetch it would still be recorded (but must not happen).
    getter = RecordingGetter(
        {good_link: FakeResponse(200, b"<html>next</html>")}
    )

    with caplog.at_level(logging.INFO, logger=TEST_LOG.name):
        run_loop(
            fake_client,
            config,
            TEST_LOG,
            should_continue=_bounded_steps(2),
            http_get=getter,
            sleep=_no_sleep,
        )

    # Only the valid job was ever fetched; the malformed payload was not.
    assert [url for url, _timeout in getter.calls] == [good_link]
    assert (tmp_path / "next.html").read_bytes() == b"<html>next</html>"

    # Both payloads left the in-progress list and the queue.
    assert peek_inprogress(fake_client, key) == []
    assert fake_client.llen(config.queue_name) == 0

    # The malformed payload was logged as skipped.
    assert any(
        "malformed" in record.getMessage().lower()
        for record in caplog.records
    )


# --- Task 9.4: connection failure exits non-zero before any claim --------


class UnreachableClient:
    """A Redis stand-in whose ``ping`` fails and whose claim path is forbidden.

    :func:`common.queue.validate_connection` calls ``ping``; raising a
    :class:`redis.RedisError` there makes it wrap and re-raise as a
    :class:`ConnectionError`, which is exactly the startup failure
    :func:`worker.__main__.main` must catch and turn into a non-zero exit. Any
    call to ``brpoplpush`` would mean a claim was attempted despite the dead
    connection, so it fails the test immediately.
    """

    def __init__(self):
        self.ping_calls = 0

    def ping(self):
        self.ping_calls += 1
        raise redis.RedisError("connection refused")

    def brpoplpush(self, *args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError(
            "claim/BRPOPLPUSH must not be attempted when the connection fails"
        )


def test_connection_failure_exits_nonzero_before_any_claim(monkeypatch, caplog):
    """A dead connection makes ``main`` return non-zero and claim nothing.

    Patch :func:`worker.__main__.create_client` to return an
    :class:`UnreachableClient` whose ``ping`` fails, so ``validate_connection``
    raises before any job is claimed. Assert ``main`` returns a non-zero exit
    code, that the connection was actually probed (``ping`` was called), and
    that no claim/``BRPOPLPUSH`` was attempted (guaranteed by the client, which
    raises if its ``brpoplpush`` is ever reached).

    Validates: Requirements 8.1
    """
    client = UnreachableClient()
    monkeypatch.setattr("worker.__main__.create_client", lambda config: client)

    with caplog.at_level(logging.ERROR):
        exit_code = main(["--worker-id", "test-worker"])

    assert exit_code != 0
    # The connection was genuinely probed, and no claim followed.
    assert client.ping_calls == 1
