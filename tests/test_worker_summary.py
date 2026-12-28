"""End-of-run summary tests for the worker (worker/__main__.py), task 12.1.

The worker logs a single ``Run summary: downloaded=… permanently_failed=…
malformed=… recovered=…`` line from :func:`worker.__main__.main`'s ``finally``
block on every exit path. These tests drive the entry point over an in-memory
``fakeredis`` queue with a bounded loop, a mocked HTTP getter, and an injected
no-op ``sleep`` so they run offline, fast, and terminating: no network, no live
Redis, and no real backoff delay.

Task 12.1 covers two cases:

* A run over a mix of saved / permanently-failed / malformed jobs logs a final
  summary whose counts match the processed jobs (``downloaded`` for 2xx saves,
  ``permanently_failed`` for exhausted retries, ``malformed`` for unparseable
  payloads), with ``recovered=0`` since nothing came from startup recovery.
* A run that claims nothing (empty queue) logs an all-zero summary.

Names here are suffixed with ``_12_1`` so later subtasks (12.2–12.4) can append
to this file without colliding.

The summary line is emitted on the ``worker`` logger, but
:func:`common.logging_setup.setup_logging` replaces the root logger's handlers
(which would discard pytest's ``caplog`` handler). These tests therefore attach
their own capturing handler directly to the ``worker`` logger, which survives
``setup_logging`` because it only touches the root handlers.

Validates: Requirements 5.1, 5.3, 5.4
"""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager

import worker.__main__ as worker_main

QUEUE_12_1 = "workerpool:jobs:summary-12-1"

# Parses a logged end-of-run summary line into its four integer counts so a
# test can assert on the numbers rather than on brittle substring matching.
_SUMMARY_RE_12_1 = re.compile(
    r"Run summary: downloaded=(\d+) permanently_failed=(\d+) "
    r"malformed=(\d+) recovered=(\d+)"
)


class _FakeResponse12_1:
    """A minimal ``requests.Response`` stand-in carrying a status and body."""

    def __init__(self, status_code: int = 200, content: bytes = b"<html>ok</html>"):
        self.status_code = status_code
        self.content = content


class _StatusMapGetter12_1:
    """A mocked ``http_get`` whose response is chosen by URL.

    ``responses`` maps a URL to a :class:`_FakeResponse12_1` or an exception
    instance to raise, so one getter can serve several jobs with mixed
    outcomes. An unmapped URL yields a default 200 response.
    """

    def __init__(self, responses: dict[str, object] | None = None):
        self._responses = responses or {}
        self.calls: list[str] = []

    def __call__(self, url: str, timeout: float) -> _FakeResponse12_1:
        self.calls.append(url)
        outcome = self._responses.get(url, _FakeResponse12_1(200))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@contextmanager
def _capture_worker_log_12_1():
    """Capture records emitted on the ``worker`` logger during the block.

    Attaches a :class:`logging.Handler` that collects records to the ``worker``
    logger. Because :func:`common.logging_setup.setup_logging` only rebinds the
    root logger's handlers, a handler added to the ``worker`` logger survives
    the ``main`` call and reliably captures the end-of-run summary line (unlike
    pytest's ``caplog`` root handler, which ``setup_logging`` replaces). The
    handler is always removed on exit so tests do not leak logging state.
    """
    records: list[logging.LogRecord] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _ListHandler()
    logger = logging.getLogger("worker")
    logger.addHandler(handler)
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)


def _bounded_should_continue_12_1(n: int):
    """Return a ``should_continue`` that yields ``True`` exactly ``n`` times.

    Bounds :func:`worker.__main__.run_loop` to a fixed number of iterations so
    the worker drains a known set of jobs (one claim per iteration) and then
    stops, keeping the test terminating offline.
    """
    state = {"left": n}

    def should_continue() -> bool:
        if state["left"] <= 0:
            return False
        state["left"] -= 1
        return True

    return should_continue


def _run_main_bounded_12_1(
    fake_client, iterations: int, getter, monkeypatch
) -> int:
    """Run :func:`worker.__main__.main` with a bounded, offline loop.

    Patches ``create_client`` to reuse the test's ``fake_client``, routes the
    real :func:`run_loop` through a bounded ``should_continue`` with the mocked
    ``getter`` and a no-op ``sleep`` (so no network or real delay occurs), and
    returns ``main``'s exit code. Because the patched ``run_loop`` still calls
    the production function, ``main``'s ``finally`` logs the real end-of-run
    summary line.
    """
    monkeypatch.setattr(worker_main, "create_client", lambda config: fake_client)

    real_run_loop = worker_main.run_loop

    def bounded_run_loop(client, config, log, counters=None, **kwargs):
        kwargs["should_continue"] = _bounded_should_continue_12_1(iterations)
        kwargs["http_get"] = getter
        kwargs["sleep"] = lambda _delay: None
        return real_run_loop(client, config, log, counters, **kwargs)

    monkeypatch.setattr(worker_main, "run_loop", bounded_run_loop)

    return worker_main.main(
        [
            "--queue-name",
            QUEUE_12_1,
            "--dequeue-timeout",
            "1",
            "--max-attempts",
            "1",
            "--retry-base-delay",
            "0",
            "--worker-id",
            "summary-12-1",
        ]
    )


def _summary_records_12_1(records) -> list[logging.LogRecord]:
    """Return the captured records whose message is an end-of-run summary."""
    return [r for r in records if _SUMMARY_RE_12_1.search(r.getMessage())]


def _parse_summary_12_1(records) -> tuple[int, int, int, int] | None:
    """Return the (downloaded, failed, malformed, recovered) summary counts.

    Scans ``records`` for the single end-of-run summary line emitted on the
    ``worker`` logger and parses its four integers; returns ``None`` when no
    summary line was logged.
    """
    for record in records:
        match = _SUMMARY_RE_12_1.search(record.getMessage())
        if match:
            return tuple(int(group) for group in match.groups())
    return None


def test_run_summary_matches_mixed_outcomes_12_1(fake_client, tmp_path, monkeypatch):
    """A mixed run logs a summary whose counts match the processed jobs.

    Enqueue three jobs that resolve to one save (2xx), one permanent failure
    (non-2xx, with ``max_attempts=1``), and one malformed payload. Drive a
    bounded ``main`` over exactly those three claims and assert the single
    end-of-run summary line reports ``downloaded=1 permanently_failed=1
    malformed=1 recovered=0`` — the outcome counters partition the processed
    jobs and nothing came from startup recovery.

    Validates: Requirements 5.1, 5.3
    """
    saved_link = "https://example.com/saved"
    failed_link = "https://example.com/failed"
    saved_payload = (
        f'{{"link": "{saved_link}", '
        f'"disk_path": "{tmp_path / "saved.html"}"}}'
    )
    failed_payload = (
        f'{{"link": "{failed_link}", '
        f'"disk_path": "{tmp_path / "failed.html"}"}}'
    )
    malformed_payload = '{"link": "https://example.com/bad"}'  # missing disk_path

    # Enqueue via LPUSH (the master's convention); claim pops from the tail, so
    # order does not matter for the aggregate summary counts asserted here.
    for payload in (saved_payload, failed_payload, malformed_payload):
        fake_client.lpush(QUEUE_12_1, payload)

    getter = _StatusMapGetter12_1(
        {
            saved_link: _FakeResponse12_1(200, b"<html>saved</html>"),
            failed_link: _FakeResponse12_1(500, b"server error"),
        }
    )

    with _capture_worker_log_12_1() as records:
        exit_code = _run_main_bounded_12_1(fake_client, 3, getter, monkeypatch)

    assert exit_code == 0

    summary = _parse_summary_12_1(records)
    assert summary is not None, "expected an end-of-run summary line"
    downloaded, permanently_failed, malformed, recovered = summary
    assert (downloaded, permanently_failed, malformed, recovered) == (1, 1, 1, 0)

    # The counted outcomes partition the three claimed jobs.
    assert downloaded + permanently_failed + malformed == 3

    # Only the two parseable jobs reached the download path; the malformed one
    # never did (so it was counted as malformed, not fetched).
    assert sorted(getter.calls) == sorted([saved_link, failed_link])

    # Exactly one summary line was logged on the worker logger.
    assert len(_summary_records_12_1(records)) == 1


def test_run_summary_all_zero_when_idle_12_1(fake_client, monkeypatch):
    """A run that claims nothing logs an all-zero summary.

    With an empty queue, each bounded iteration times out (claims nothing) and
    the worker processes no jobs. Assert ``main`` still logs a single end-of-run
    summary line reporting ``downloaded=0 permanently_failed=0 malformed=0
    recovered=0``.

    Validates: Requirements 5.3, 5.4
    """
    assert fake_client.llen(QUEUE_12_1) == 0

    # This getter must never be called: there is nothing to download. A single
    # bounded iteration times out once on the empty queue (one short blocking
    # claim) and then stops, keeping the test fast.
    getter = _StatusMapGetter12_1({})

    with _capture_worker_log_12_1() as records:
        exit_code = _run_main_bounded_12_1(fake_client, 1, getter, monkeypatch)

    assert exit_code == 0
    assert getter.calls == []

    summary = _parse_summary_12_1(records)
    assert summary == (0, 0, 0, 0)

    assert len(_summary_records_12_1(records)) == 1


# ---------------------------------------------------------------------------
# Task 12.2: end-of-run summary is still logged after a KeyboardInterrupt.
#
# ``worker.__main__.main`` wraps recovery + the claim loop in a
# ``try/except KeyboardInterrupt/finally``: a Ctrl+C raised mid-run is caught,
# a shutdown line is logged, the ``finally`` still emits the single run-summary
# line, and ``main`` returns 0. These tests drive the real ``main`` so the loop
# processes a known number of jobs and then raises ``KeyboardInterrupt`` on the
# next iteration, and assert the summary reflects exactly the jobs completed
# before the interrupt (not the ones left unclaimed on the queue).
#
# Validates: Requirements 5.2
# ---------------------------------------------------------------------------

QUEUE_12_2 = "workerpool:jobs:summary-12-2"


def _interrupt_after_should_continue_12_2(n: int):
    """Return a ``should_continue`` that allows ``n`` iterations then Ctrl+Cs.

    Yields ``True`` for the first ``n`` calls (so :func:`worker.__main__.run_loop`
    claims and fully processes ``n`` jobs) and raises :class:`KeyboardInterrupt`
    on call ``n + 1``, simulating a Ctrl+C arriving after some jobs are done.
    Because ``should_continue`` is evaluated at the top of each iteration, the
    interrupt fires before any further claim, so exactly ``n`` jobs are tallied
    on the shared counters before :func:`main` catches the interrupt.
    """
    state = {"left": n}

    def should_continue() -> bool:
        if state["left"] <= 0:
            raise KeyboardInterrupt
        state["left"] -= 1
        return True

    return should_continue


def _run_main_interrupted_12_2(
    fake_client, process_before_interrupt: int, getter, monkeypatch
) -> int:
    """Run :func:`worker.__main__.main`, interrupting the loop after some jobs.

    Mirrors ``_run_main_bounded_12_1`` but injects an interrupting
    ``should_continue`` (see :func:`_interrupt_after_should_continue_12_2`) so
    the real :func:`run_loop` processes ``process_before_interrupt`` jobs and
    then propagates a :class:`KeyboardInterrupt`. ``main``'s ``try/finally``
    catches it, logs the run summary, and returns its exit code, which this
    helper returns. The mocked ``getter`` and a no-op ``sleep`` keep the run
    offline and fast.
    """
    monkeypatch.setattr(worker_main, "create_client", lambda config: fake_client)

    real_run_loop = worker_main.run_loop

    def interrupting_run_loop(client, config, log, counters=None, **kwargs):
        kwargs["should_continue"] = _interrupt_after_should_continue_12_2(
            process_before_interrupt
        )
        kwargs["http_get"] = getter
        kwargs["sleep"] = lambda _delay: None
        return real_run_loop(client, config, log, counters, **kwargs)

    monkeypatch.setattr(worker_main, "run_loop", interrupting_run_loop)

    return worker_main.main(
        [
            "--queue-name",
            QUEUE_12_2,
            "--dequeue-timeout",
            "1",
            "--max-attempts",
            "1",
            "--retry-base-delay",
            "0",
            "--worker-id",
            "summary-12-2",
        ]
    )


def test_run_summary_logged_after_interrupt_12_2(fake_client, tmp_path, monkeypatch):
    """A Ctrl+C mid-run still logs a summary of jobs done before the interrupt.

    Enqueue three downloadable jobs but let the loop process only two before a
    :class:`KeyboardInterrupt` fires on the next iteration. Assert ``main``
    returns 0 (clean shutdown), a single end-of-run summary line is still
    logged, and it reports exactly the two completed downloads
    (``downloaded=2``) with no counts for the untouched third job — the
    interrupt is caught in ``main``'s ``try/except`` and the summary is emitted
    from the ``finally`` regardless.

    Validates: Requirements 5.2
    """
    links = [
        "https://example.com/one",
        "https://example.com/two",
        "https://example.com/three",
    ]
    for index, link in enumerate(links):
        payload = (
            f'{{"link": "{link}", '
            f'"disk_path": "{tmp_path / f"page{index}.html"}"}}'
        )
        fake_client.lpush(QUEUE_12_2, payload)

    getter = _StatusMapGetter12_1(
        {link: _FakeResponse12_1(200, b"<html>ok</html>") for link in links}
    )

    with _capture_worker_log_12_1() as records:
        exit_code = _run_main_interrupted_12_2(fake_client, 2, getter, monkeypatch)

    # Clean shutdown despite the interrupt.
    assert exit_code == 0

    # Exactly one summary line was logged, reflecting the two jobs finished
    # before the interrupt (the third was never claimed).
    assert len(_summary_records_12_1(records)) == 1
    summary = _parse_summary_12_1(records)
    assert summary == (2, 0, 0, 0)

    # Only the first two links were fetched; the third remains on the queue.
    assert getter.calls == links[:2]
    assert fake_client.llen(QUEUE_12_2) == 1


def test_run_summary_logged_on_immediate_interrupt_12_2(
    fake_client, monkeypatch
):
    """An interrupt before any job still logs an all-zero summary and exits 0.

    With zero jobs processed before the interrupt, the loop raises on its first
    ``should_continue`` check and claims nothing. Assert ``main`` still returns
    0 and logs a single all-zero end-of-run summary line, proving the summary
    is emitted on the interrupt path even when no work was done.

    Validates: Requirements 5.2
    """
    assert fake_client.llen(QUEUE_12_2) == 0

    getter = _StatusMapGetter12_1({})

    with _capture_worker_log_12_1() as records:
        exit_code = _run_main_interrupted_12_2(fake_client, 0, getter, monkeypatch)

    assert exit_code == 0
    assert getter.calls == []
    assert len(_summary_records_12_1(records)) == 1
    assert _parse_summary_12_1(records) == (0, 0, 0, 0)


# ---------------------------------------------------------------------------
# Task 12.3: recovered jobs increment both the recovered side tally and their
# own outcome counter.
#
# ``worker.__main__.recover_inprogress`` reprocesses every payload left on this
# worker's in-progress list (from a prior crash) by calling ``handle_claim``
# with ``recovered=True``. ``handle_claim`` records exactly one outcome counter
# (downloaded / permanently_failed / malformed) AND, because ``recovered`` is
# true, also calls ``record_recovered``. This test preloads the in-progress
# list with a mix of jobs that save, permanently fail, and are malformed, runs
# recovery over a fresh ``RunCounters`` with a mocked HTTP getter and a no-op
# ``sleep``, and asserts the recovered side tally equals the number of recovered
# jobs and that every recovered job is also partitioned under its outcome — so
# for this recovery-only scenario ``recovered == downloaded + permanently_failed
# + malformed``.
#
# Validates: Requirements 4.5
# ---------------------------------------------------------------------------

from worker.config import WorkerConfig, inprogress_name  # noqa: E402
from worker.stats import RunCounters  # noqa: E402

QUEUE_12_3 = "workerpool:jobs:summary-12-3"
WORKER_ID_12_3 = "summary-12-3"


def _worker_config_12_3(max_attempts: int = 1) -> WorkerConfig:
    """Build a ``WorkerConfig`` whose in-progress key the test can preload.

    Pins ``queue_name`` and ``worker_id`` so :func:`worker.config.inprogress_name`
    resolves to a known key the test seeds directly, sets ``max_attempts`` low
    and ``retry_base_delay`` to 0 so permanent failures resolve immediately, and
    leaves the other fields at their dataclass defaults (unused by recovery).
    """
    return WorkerConfig(
        queue_name=QUEUE_12_3,
        worker_id=WORKER_ID_12_3,
        max_attempts=max_attempts,
        retry_base_delay=0.0,
    )


def test_recovered_jobs_increment_recovered_and_outcome_12_3(
    fake_client, tmp_path, monkeypatch
):
    """Recovery tallies each job under both ``recovered`` and its outcome.

    Preload this worker's in-progress list with four jobs: two that download
    successfully (2xx), one that permanently fails (non-2xx with
    ``max_attempts=1``), and one malformed payload (missing ``disk_path``).
    Run :func:`worker.__main__.recover_inprogress` over a fresh ``RunCounters``
    with a mocked ``http_get`` and a no-op ``sleep`` (offline, no delay), then
    assert the outcome counters partition the four jobs
    (``downloaded=2 permanently_failed=1 malformed=1``), the ``recovered`` side
    tally equals the four recovered jobs, and — since every claimed job here came
    from recovery — ``recovered == downloaded + permanently_failed + malformed``.
    The two parseable, downloadable jobs are the only ones fetched, and recovery
    acknowledges every job so the in-progress list is drained.

    Validates: Requirements 4.5
    """
    config = _worker_config_12_3(max_attempts=1)

    saved_link_a = "https://example.com/recovered-a"
    saved_link_b = "https://example.com/recovered-b"
    failed_link = "https://example.com/recovered-failed"
    saved_payload_a = (
        f'{{"link": "{saved_link_a}", '
        f'"disk_path": "{tmp_path / "rec_a.html"}"}}'
    )
    saved_payload_b = (
        f'{{"link": "{saved_link_b}", '
        f'"disk_path": "{tmp_path / "rec_b.html"}"}}'
    )
    failed_payload = (
        f'{{"link": "{failed_link}", '
        f'"disk_path": "{tmp_path / "rec_failed.html"}"}}'
    )
    malformed_payload = '{"link": "https://example.com/rec-bad"}'  # no disk_path
    recovered_payloads = [
        saved_payload_a,
        saved_payload_b,
        failed_payload,
        malformed_payload,
    ]

    # Seed the worker's in-progress list directly, as a prior crash would have
    # left it (claimed but not acknowledged). The key is the exact one recovery
    # reads via ``inprogress_name(config)``.
    inprogress_key = inprogress_name(config)
    for payload in recovered_payloads:
        fake_client.rpush(inprogress_key, payload)
    assert fake_client.llen(inprogress_key) == len(recovered_payloads)

    getter = _StatusMapGetter12_1(
        {
            saved_link_a: _FakeResponse12_1(200, b"<html>a</html>"),
            saved_link_b: _FakeResponse12_1(200, b"<html>b</html>"),
            failed_link: _FakeResponse12_1(500, b"server error"),
        }
    )

    counters = RunCounters()

    with _capture_worker_log_12_1():
        worker_main.recover_inprogress(
            fake_client,
            config,
            logging.getLogger("worker"),
            counters,
            http_get=getter,
            sleep=lambda _delay: None,
        )

    fields = counters.summary_fields()

    # Each recovered job is partitioned under exactly one outcome.
    assert fields["downloaded"] == 2
    assert fields["permanently_failed"] == 1
    assert fields["malformed"] == 1

    # The recovered side tally equals the number of recovered jobs...
    assert fields["recovered"] == len(recovered_payloads)
    # ...and since every job here came from recovery, it equals the outcome sum.
    assert (
        fields["recovered"]
        == fields["downloaded"] + fields["permanently_failed"] + fields["malformed"]
    )
    assert counters.processed == len(recovered_payloads)

    # Only the parseable, downloadable jobs reached the HTTP path; the malformed
    # payload never did.
    assert sorted(getter.calls) == sorted([saved_link_a, saved_link_b, failed_link])

    # Recovery acknowledges every job, so the in-progress list is fully drained.
    assert fake_client.llen(inprogress_key) == 0


# ---------------------------------------------------------------------------
# Task 12.4: the optional periodic monitor on, off, and non-blocking.
#
# ``worker.__main__.make_monitor(interval, counters, log, *, now=...)`` builds a
# throttled callback the claim loop invokes once per iteration. When
# ``interval > 0`` it logs the current run counters (a ``Monitor: ...`` line)
# each time the injected ``now`` clock has advanced at least ``interval`` since
# the last emission; when ``interval <= 0`` it is a no-op. ``run_loop`` calls
# the monitor exactly once per iteration, after any claim, and the monitor only
# reads counters and logs, so it cannot change the processed count.
#
# These tests cover three behaviors (design Property / Requirements 8.1–8.3):
#   1. interval > 0 with an injected fake clock -> periodic ``Monitor:`` lines
#      are emitted at the interval (count asserted against clock advances).
#   2. interval = 0 -> no ``Monitor:`` lines, but the end-of-run ``Run summary:``
#      line is still logged by ``main``.
#   3. the monitor never changes the processed count: the same jobs yield the
#      same summary with and without an active monitor.
#
# Periodic ``Monitor:`` lines are distinguished from the single final
# ``Run summary:`` line (matched by ``_SUMMARY_RE_12_1``) when counting.
#
# Validates: Requirements 8.1, 8.2, 8.3
# ---------------------------------------------------------------------------

QUEUE_12_4 = "workerpool:jobs:summary-12-4"


class _FakeClock12_4:
    """A manually advanced monotonic clock for driving the periodic monitor.

    ``make_monitor`` reads the current time through the injected ``now``
    callable. Using this clock as ``now`` (and never the real wall clock) lets a
    test deterministically control when the monitor's interval has elapsed by
    calling :meth:`advance`, so emission counts are exact and the test needs no
    real delay.
    """

    def __init__(self, start: float = 0.0):
        self._now = start

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        """Move the clock forward by ``seconds`` (no wall-clock time passes)."""
        self._now += seconds


def _monitor_records_12_4(records) -> list[logging.LogRecord]:
    """Return captured records that are periodic monitor lines.

    A periodic emission logs ``"Monitor: %s"`` with the counters, which is
    distinct from the single end-of-run ``Run summary: ...`` line; filtering on
    the ``Monitor:`` prefix (and excluding any summary line) isolates the
    periodic records so a test can count them exactly.
    """
    return [
        r
        for r in records
        if r.getMessage().startswith("Monitor:")
        and not _SUMMARY_RE_12_1.search(r.getMessage())
    ]


def test_periodic_monitor_emits_at_interval_12_4():
    """An enabled monitor logs one counter line each time the interval elapses.

    Build ``make_monitor`` with ``interval=5`` over a fresh ``RunCounters`` and
    a :class:`_FakeClock12_4` seeded at 0 (so the last-emission time starts at
    0). Then exercise the throttle with the injected clock:

    * calling before the interval elapses emits nothing;
    * advancing to exactly the interval emits one line and resets the baseline;
    * staying short of the next interval emits nothing;
    * advancing past the interval again emits a second line;
    * a long jump still emits only one line per call (the callback fires once
      per loop iteration by construction, so it does not catch up on missed
      intervals).

    The final ``Monitor:`` count equals the number of intervals that were
    crossed at a call, confirming periodic emission is driven by the injected
    clock (Requirement 8.1).

    Validates: Requirements 8.1
    """
    counters = RunCounters()
    clock = _FakeClock12_4(start=0.0)
    log = logging.getLogger("worker")

    with _capture_worker_log_12_1() as records:
        monitor = worker_main.make_monitor(5.0, counters, log, now=clock)

        # Not yet one interval since construction (t=0): no emission.
        clock.advance(2.0)  # t=2
        monitor()
        assert len(_monitor_records_12_4(records)) == 0

        # Exactly one interval elapsed (t=5): first emission, baseline resets.
        clock.advance(3.0)  # t=5
        monitor()
        assert len(_monitor_records_12_4(records)) == 1

        # Short of the next interval (t=8, only 3s since last): no emission.
        clock.advance(3.0)  # t=8
        monitor()
        assert len(_monitor_records_12_4(records)) == 1

        # Past the next interval (t=11, 6s since last): second emission.
        clock.advance(3.0)  # t=11
        monitor()
        assert len(_monitor_records_12_4(records)) == 2

        # A long jump still emits only once per call (no catch-up): third.
        clock.advance(100.0)  # t=111
        monitor()
        assert len(_monitor_records_12_4(records)) == 3

    # No real processing happened, so the monitor reported all-zero counts and
    # left the counters untouched.
    assert counters.processed == 0


def test_periodic_monitor_reports_live_counts_12_4():
    """Each periodic line reports the counters as they stand at emission time.

    Drive ``make_monitor`` with ``interval=1`` and a fake clock while mutating a
    shared ``RunCounters`` between emissions. Assert the monitor emits a line
    only once per elapsed interval and that the logged counter snapshot grows
    with the recorded outcomes — the monitor reads live counts rather than a
    stale copy (Requirement 8.1).

    Validates: Requirements 8.1
    """
    counters = RunCounters()
    clock = _FakeClock12_4(start=0.0)
    log = logging.getLogger("worker")

    with _capture_worker_log_12_1() as records:
        monitor = worker_main.make_monitor(1.0, counters, log, now=clock)

        counters.record_downloaded()
        clock.advance(1.0)  # t=1: first emission, downloaded=1 so far
        monitor()

        counters.record_downloaded()
        counters.record_malformed()
        clock.advance(1.0)  # t=2: second emission, downloaded=2 malformed=1
        monitor()

    monitor_lines = _monitor_records_12_4(records)
    assert len(monitor_lines) == 2

    # The first snapshot shows one download; the second shows the later totals.
    # ``log.info("Monitor: %s", fields)`` stores the lone dict arg as
    # ``record.args`` directly (logging unwraps a single mapping argument), so
    # read it without indexing.
    first_fields = monitor_lines[0].args
    second_fields = monitor_lines[1].args
    assert first_fields["downloaded"] == 1
    assert second_fields["downloaded"] == 2
    assert second_fields["malformed"] == 1


def test_disabled_monitor_emits_no_periodic_lines_but_summary_12_4(
    fake_client, tmp_path, monkeypatch
):
    """With ``monitor_interval=0`` no periodic lines appear, summary still does.

    Run a bounded ``main`` over two downloadable jobs with ``--monitor-interval
    0`` (periodic monitoring disabled). Assert the run logs no ``Monitor:`` line
    at all, yet still logs the single end-of-run ``Run summary:`` line reporting
    the two downloads — disabling the monitor silences only the periodic output,
    not the summary (Requirement 8.2).

    Validates: Requirements 8.2
    """
    links = ["https://example.com/off-a", "https://example.com/off-b"]
    for index, link in enumerate(links):
        payload = (
            f'{{"link": "{link}", '
            f'"disk_path": "{tmp_path / f"off{index}.html"}"}}'
        )
        fake_client.lpush(QUEUE_12_4, payload)

    getter = _StatusMapGetter12_1(
        {link: _FakeResponse12_1(200, b"<html>ok</html>") for link in links}
    )

    monkeypatch.setattr(worker_main, "create_client", lambda config: fake_client)

    real_run_loop = worker_main.run_loop

    def bounded_run_loop(client, config, log, counters=None, **kwargs):
        # Keep the production monitor (built in main from monitor_interval=0, a
        # no-op); only bound the loop and inject the offline getter/sleep.
        kwargs["should_continue"] = _bounded_should_continue_12_1(len(links))
        kwargs["http_get"] = getter
        kwargs["sleep"] = lambda _delay: None
        return real_run_loop(client, config, log, counters, **kwargs)

    monkeypatch.setattr(worker_main, "run_loop", bounded_run_loop)

    with _capture_worker_log_12_1() as records:
        exit_code = worker_main.main(
            [
                "--queue-name",
                QUEUE_12_4,
                "--dequeue-timeout",
                "1",
                "--max-attempts",
                "1",
                "--retry-base-delay",
                "0",
                "--worker-id",
                "summary-12-4-off",
                "--monitor-interval",
                "0",
            ]
        )

    assert exit_code == 0

    # Periodic monitoring disabled: no Monitor: lines.
    assert _monitor_records_12_4(records) == []

    # ...but the end-of-run summary is still logged, reflecting both downloads.
    assert len(_summary_records_12_1(records)) == 1
    assert _parse_summary_12_1(records) == (2, 0, 0, 0)


def _run_loop_with_monitor_12_4(fake_client, monitor, getter):
    """Run a bounded ``run_loop`` over the ``QUEUE_12_4`` jobs and return counts.

    Drives the real :func:`worker.__main__.run_loop` directly (not through
    ``main``) with a fresh ``RunCounters``, the given ``monitor`` callback, the
    offline ``getter``, and a no-op ``sleep``, bounding it to the number of jobs
    currently on the queue. Returns the resulting ``RunCounters`` so a caller
    can compare processed counts with and without an active monitor.
    """
    config = WorkerConfig(
        queue_name=QUEUE_12_4,
        worker_id="summary-12-4-cmp",
        dequeue_timeout=1,
        max_attempts=1,
        retry_base_delay=0.0,
    )
    job_count = fake_client.llen(QUEUE_12_4)
    counters = RunCounters()
    worker_main.run_loop(
        fake_client,
        config,
        logging.getLogger("worker"),
        counters,
        should_continue=_bounded_should_continue_12_1(job_count),
        monitor=monitor,
        http_get=getter,
        sleep=lambda _delay: None,
    )
    return counters


def test_monitor_does_not_change_processed_count_12_4(fake_client, tmp_path):
    """The same jobs yield the same processed counts with and without a monitor.

    Process an identical set of jobs (one save, one permanent failure, one
    malformed) twice over fresh queues: once with the no-op monitor and once
    with an enabled ``make_monitor`` driven by a fake clock that fires on every
    iteration. Assert both runs produce the same ``summary_fields()`` and the
    same ``processed`` total, and that the active monitor did emit periodic
    lines — proving the periodic logging observes the run without altering how
    many jobs are claimed and processed (Requirement 8.3).

    Validates: Requirements 8.3
    """

    def enqueue_jobs() -> _StatusMapGetter12_1:
        saved_link = "https://example.com/cmp-saved"
        failed_link = "https://example.com/cmp-failed"
        saved_payload = (
            f'{{"link": "{saved_link}", '
            f'"disk_path": "{tmp_path / "cmp_saved.html"}"}}'
        )
        failed_payload = (
            f'{{"link": "{failed_link}", '
            f'"disk_path": "{tmp_path / "cmp_failed.html"}"}}'
        )
        malformed_payload = '{"link": "https://example.com/cmp-bad"}'
        for payload in (saved_payload, failed_payload, malformed_payload):
            fake_client.lpush(QUEUE_12_4, payload)
        return _StatusMapGetter12_1(
            {
                saved_link: _FakeResponse12_1(200, b"<html>ok</html>"),
                failed_link: _FakeResponse12_1(500, b"server error"),
            }
        )

    # Baseline run: the loop's default no-op monitor.
    getter_baseline = enqueue_jobs()
    baseline = _run_loop_with_monitor_12_4(
        fake_client, lambda: None, getter_baseline
    )

    # Monitored run: an enabled monitor that fires on every iteration (the fake
    # clock jumps a full interval before each call).
    counters_for_monitor = RunCounters()
    clock = _FakeClock12_4(start=0.0)
    inner_monitor = worker_main.make_monitor(
        1.0, counters_for_monitor, logging.getLogger("worker"), now=clock
    )

    def ticking_monitor() -> None:
        clock.advance(1.0)
        inner_monitor()

    getter_monitored = enqueue_jobs()
    with _capture_worker_log_12_1() as records:
        monitored = _run_loop_with_monitor_12_4(
            fake_client, ticking_monitor, getter_monitored
        )

    # The monitor did run and emit periodic lines (one per iteration).
    assert len(_monitor_records_12_4(records)) >= 1

    # Processing is identical with and without the monitor.
    assert monitored.summary_fields() == baseline.summary_fields()
    assert monitored.processed == baseline.processed == 3
    assert baseline.summary_fields() == {
        "downloaded": 1,
        "permanently_failed": 1,
        "malformed": 1,
        "recovered": 0,
    }
