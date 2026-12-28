"""Worker entry point for the WorkerPool job queue.

Phase 5: a reliable, scalable download loop. The worker validates the Redis
connection once on startup (failing fast on a dead server), recovers any jobs
left on its own per-worker in-progress list by a previous crash, then
repeatedly *claims* one job at a time with ``BRPOPLPUSH`` (atomically moving it
from the main queue to the in-progress list so it is never lost). Each claimed
job is parsed, downloaded with bounded retries and exponential backoff, and
saved to its ``disk_path``; whatever the outcome (saved, permanently failed, or
malformed) the job is acknowledged exactly once so it leaves the in-progress
list. A single job's failure never stops the loop. Multiple ``python -m worker``
processes with distinct worker ids cooperate as competing consumers on one
queue. An empty-queue timeout logs and keeps waiting; Ctrl+C stops the worker
cleanly with exit 0. Runnable as ``python -m worker``.

Phase 6 adds observability without changing that behavior: one
:class:`~worker.stats.RunCounters` tallies each claimed job under exactly one
outcome (saved / permanently failed / malformed) plus a recovered side tally,
an optional periodic monitor logs the running counts at a configured interval,
and a single ``Run summary`` line is logged in a ``finally`` on every exit path
(normal, drained queue, or ``KeyboardInterrupt``). Logging format and file
output follow the resolved config via :func:`worker.config.log_options`.
"""

from __future__ import annotations

import enum
import logging
import sys
import time
from typing import Callable

from common.logging_setup import setup_logging
from common.messages import MessageValidationError, parse_message
from common.queue import (
    acknowledge,
    claim,
    create_client,
    peek_inprogress,
    validate_connection,
)
from worker.config import (
    WorkerConfig,
    inprogress_name,
    load_worker_config,
    log_options,
)
from worker.download import DownloadError, HttpGet, default_http_get
from worker.retry import RetryPolicy, download_with_retry
from worker.stats import RunCounters


class Outcome(enum.Enum):
    """Terminal disposition of a single claimed job.

    Each claimed payload resolves to exactly one of these outcomes, which maps
    one-to-one to a :class:`~worker.stats.RunCounters` outcome counter:
    ``SAVED`` to ``record_downloaded``, ``FAILED`` to
    ``record_permanently_failed``, and ``MALFORMED`` to ``record_malformed``.
    """

    SAVED = "saved"
    FAILED = "failed"
    MALFORMED = "malformed"


def make_monitor(
    interval: float,
    counters: RunCounters,
    log: logging.Logger,
    *,
    now: Callable[[], float] = time.monotonic,
) -> Callable[[], None]:
    """Build a throttled callback that periodically logs the run counters.

    When ``interval <= 0`` periodic monitoring is disabled and a no-op callable
    is returned. Otherwise the returned closure tracks the time of its last
    emission (seeded to construction time via ``now()``) and, on each call,
    compares the injected ``now`` clock against that timestamp: once ``interval``
    seconds have elapsed it logs ``counters.summary_fields()`` and resets the
    last-emission time. The callback only reads ``counters`` and logs, so it
    never blocks the claim loop and needs no threads. ``now`` is injectable so
    tests can drive emissions with a fake clock.
    """
    if interval <= 0:
        return lambda: None

    last = now()

    def monitor() -> None:
        nonlocal last
        current = now()
        if current - last >= interval:
            log.info("Monitor: %s", counters.summary_fields())
            last = current

    return monitor


def process_claimed(
    payload: str,
    config: WorkerConfig,
    log: logging.Logger,
    *,
    http_get: HttpGet,
    sleep: Callable[[float], None],
) -> Outcome:
    """Parse, download, and save one claimed payload; never raises.

    Parses ``payload`` with :func:`common.messages.parse_message`. A
    :class:`MessageValidationError` (malformed payload) is logged with its cause
    and :attr:`Outcome.MALFORMED` is returned without attempting a download. A
    valid job is downloaded with :func:`worker.retry.download_with_retry` using
    the config's :class:`~worker.retry.RetryPolicy`; on success the ``link`` and
    ``disk_path`` are logged and :attr:`Outcome.SAVED` is returned. When every
    attempt fails the exhausted :class:`DownloadError` is logged with the
    ``link`` and last cause and :attr:`Outcome.FAILED` is returned. This
    function never raises, so the caller can always acknowledge the job.
    """
    try:
        job = parse_message(payload)
    except MessageValidationError as exc:
        log.error("Skipping malformed message: %s", exc)
        return Outcome.MALFORMED

    policy = RetryPolicy(
        max_attempts=config.max_attempts,
        base_delay=config.retry_base_delay,
    )
    try:
        result = download_with_retry(
            job,
            config.http_timeout,
            policy,
            http_get=http_get,
            sleep=sleep,
            log=log,
        )
    except DownloadError as exc:
        log.error("Permanently failed %s: %s", exc.link, exc.cause)
        return Outcome.FAILED
    log.info("Downloaded %s -> %s", result.link, result.disk_path)
    return Outcome.SAVED


_OUTCOME_RECORDERS: dict[Outcome, Callable[[RunCounters], None]] = {
    Outcome.SAVED: RunCounters.record_downloaded,
    Outcome.FAILED: RunCounters.record_permanently_failed,
    Outcome.MALFORMED: RunCounters.record_malformed,
}


def handle_claim(
    client,
    payload: str,
    config: WorkerConfig,
    log: logging.Logger,
    counters: RunCounters | None = None,
    *,
    recovered: bool = False,
    http_get: HttpGet,
    sleep: Callable[[float], None],
) -> None:
    """Process one claimed ``payload``, tally it, then acknowledge it once.

    Delegates to :func:`process_claimed`, records exactly one outcome counter on
    ``counters`` according to the returned :class:`Outcome` (``SAVED`` ->
    ``record_downloaded``, ``FAILED`` -> ``record_permanently_failed``,
    ``MALFORMED`` -> ``record_malformed``), and when ``recovered`` is true also
    calls ``record_recovered`` (an orthogonal side tally). In a ``finally``
    block it always removes the payload from this worker's in-progress list with
    :func:`common.queue.acknowledge`, so saved, permanently-failed, and
    malformed jobs all reach a terminal state and leave the in-progress list
    exactly once. ``counters`` defaults to a throwaway :class:`RunCounters` so
    callers that do not track a run (e.g. existing Phase 5 tests) keep working.
    """
    if counters is None:
        counters = RunCounters()
    try:
        outcome = process_claimed(
            payload, config, log, http_get=http_get, sleep=sleep
        )
        _OUTCOME_RECORDERS[outcome](counters)
        if recovered:
            counters.record_recovered()
    finally:
        acknowledge(client, inprogress_name(config), payload)


def recover_inprogress(
    client,
    config: WorkerConfig,
    log: logging.Logger,
    counters: RunCounters | None = None,
    *,
    http_get: HttpGet,
    sleep: Callable[[float], None],
) -> None:
    """Reprocess jobs left on this worker's in-progress list by a prior crash.

    Reads every payload currently on this worker's in-progress list with
    :func:`common.queue.peek_inprogress` and runs :func:`handle_claim` on each
    with ``recovered=True``, so a job claimed but not acknowledged before a
    crash is downloaded, saved, acknowledged, and tallied (both under its
    outcome and under ``recovered``) on the next startup (no loss). Each
    recovered payload is logged with its ``link`` (or noted as malformed when it
    cannot be parsed). Runs once before the main loop. ``counters`` defaults to
    a throwaway :class:`RunCounters` for callers that do not track a run.
    """
    if counters is None:
        counters = RunCounters()
    for payload in peek_inprogress(client, inprogress_name(config)):
        try:
            link = parse_message(payload)["link"]
        except MessageValidationError:
            log.warning("Recovering malformed in-progress payload")
        else:
            log.info("Recovering in-progress job: %s", link)
        handle_claim(
            client,
            payload,
            config,
            log,
            counters,
            recovered=True,
            http_get=http_get,
            sleep=sleep,
        )


def run_loop(
    client,
    config: WorkerConfig,
    log: logging.Logger,
    counters: RunCounters | None = None,
    *,
    should_continue: Callable[[], bool] = lambda: True,
    monitor: Callable[[], None] = lambda: None,
    http_get: HttpGet = default_http_get,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Claim, download, save, and acknowledge jobs until ``should_continue()``.

    Each iteration claims one job with :func:`common.queue.claim` using the
    configured ``dequeue_timeout``: ``None`` (empty-queue timeout) is logged and
    the loop continues; a claimed payload is passed to :func:`handle_claim`,
    which downloads, saves, acknowledges, and tallies it on ``counters``. A
    single job's failure is confined to :func:`handle_claim` and never stops the
    loop. ``monitor`` is invoked exactly once per iteration (after any claim) to
    emit periodic counter logs; it defaults to a no-op and, by construction,
    only reads counters and logs so it cannot block claiming.
    ``should_continue`` is injectable so tests can bound the loop; in production
    it is a constant ``True``. ``counters`` defaults to a throwaway
    :class:`RunCounters` for callers that do not track a run. ``http_get`` and
    ``sleep`` are injectable for offline testing.
    """
    if counters is None:
        counters = RunCounters()
    while should_continue():
        payload = claim(
            client,
            config.queue_name,
            inprogress_name(config),
            config.dequeue_timeout,
        )
        if payload is not None:
            handle_claim(
                client,
                payload,
                config,
                log,
                counters,
                http_get=http_get,
                sleep=sleep,
            )
        else:
            log.info("Queue empty (timeout); waiting")
        monitor()


def main(argv: list[str] | None = None) -> int:
    """Run the worker: configure, validate, recover, then consume jobs.

    Loads the worker config, sets up logging, creates the Redis client, and
    validates the connection before any claim (returning ``1`` and logging when
    the connection cannot be validated, before any run begins and with no run
    summary). On a good connection it builds one :class:`~worker.stats.RunCounters`
    and a periodic monitor from ``monitor_interval``, recovers this worker's
    in-progress list, then runs the main claim loop, all wrapped in a
    ``try/finally`` so a single ``Run summary`` line is logged on every exit
    path (normal, drained queue, or ``KeyboardInterrupt``). Returns ``0``,
    including a clean Ctrl+C shutdown.
    """
    config = load_worker_config(argv)
    log = setup_logging("worker", config.log_level, **log_options(config))
    client = create_client(config)
    try:
        validate_connection(client)
    except ConnectionError as e:
        log.error("Redis connection failed: %s", e)
        return 1
    log.info(
        "Redis connection OK; worker %s consuming from %s",
        config.worker_id,
        config.queue_name,
    )
    counters = RunCounters()
    monitor = make_monitor(config.monitor_interval, counters, log)
    try:
        recover_inprogress(
            client,
            config,
            log,
            counters,
            http_get=default_http_get,
            sleep=time.sleep,
        )
        run_loop(client, config, log, counters, monitor=monitor)
    except KeyboardInterrupt:
        log.info("Interrupted; shutting down")
    finally:
        fields = counters.summary_fields()
        log.info(
            "Run summary: downloaded=%d permanently_failed=%d "
            "malformed=%d recovered=%d",
            fields["downloaded"],
            fields["permanently_failed"],
            fields["malformed"],
            fields["recovered"],
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
