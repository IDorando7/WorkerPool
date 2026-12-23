"""Worker entry point for the WorkerPool job queue.

Phase 4: a running download loop. The worker validates the Redis connection
once on startup (failing fast on a dead server), then repeatedly dequeues one
job at a time, downloads the HTML at the job's ``link`` over HTTP, and writes it
to the job's ``disk_path``. A single job's failure (bad HTTP status, network
error, timeout, malformed message, or filesystem error) is logged and skipped so
the loop keeps going. The worker is long-running: an empty-queue timeout logs
and keeps waiting; Ctrl+C stops it cleanly with exit 0. Runnable as
``python -m worker``.
"""

from __future__ import annotations

import logging
import sys
from typing import Callable

from common.logging_setup import setup_logging
from common.messages import MessageValidationError
from common.queue import create_client, dequeue, validate_connection
from worker.config import WorkerConfig, load_worker_config
from worker.download import DownloadError, HttpGet, default_http_get, download_job


def process_job(
    job: dict,
    http_timeout: float,
    log: logging.Logger,
    *,
    http_get: HttpGet,
) -> bool:
    """Download and save one job, logging the outcome; never raises.

    Logs the job's ``link`` at INFO before downloading. On success logs the
    ``link`` and ``disk_path`` and returns ``True``. On :class:`DownloadError`
    logs at error level with the ``link`` and cause and returns ``False``.
    """
    link = job["link"]
    log.info("Processing job: %s", link)
    try:
        result = download_job(job, http_timeout, http_get=http_get)
    except DownloadError as exc:
        log.error("Download failed for %s: %s", link, exc.cause)
        return False
    log.info("Downloaded %s -> %s", result.link, result.disk_path)
    return True


def run_loop(
    client,
    config: WorkerConfig,
    log: logging.Logger,
    *,
    should_continue: Callable[[], bool] = lambda: True,
    http_get: HttpGet = default_http_get,
) -> None:
    """Dequeue, download, and save jobs until ``should_continue()`` is False.

    Each iteration dequeues one job with the configured ``dequeue_timeout``:
    ``None`` (empty-queue timeout) is logged and the loop continues; a
    :class:`MessageValidationError` (malformed payload) is logged with its cause
    and the loop continues without a download; a valid job is passed to
    :func:`process_job`. A single job's failure never stops the loop.
    ``should_continue`` is injectable so tests can bound the loop; in production
    it is a constant ``True``.
    """
    while should_continue():
        try:
            job = dequeue(client, config.queue_name, config.dequeue_timeout)
        except MessageValidationError as exc:
            log.error("Skipping malformed message: %s", exc)
            continue
        if job is None:
            log.info("Queue empty (timeout); waiting")
            continue
        process_job(job, config.http_timeout, log, http_get=http_get)


def main(argv: list[str] | None = None) -> int:
    """Run the worker: configure, validate the connection, then consume jobs.

    Returns ``1`` when the Redis connection cannot be validated (before any
    dequeue) and ``0`` otherwise, including a clean Ctrl+C shutdown.
    """
    config = load_worker_config(argv)
    log = setup_logging("worker", config.log_level)
    client = create_client(config)
    try:
        validate_connection(client)
    except ConnectionError as e:
        log.error("Redis connection failed: %s", e)
        return 1
    log.info("Redis connection OK; consuming from %s", config.queue_name)
    try:
        run_loop(client, config, log)
    except KeyboardInterrupt:
        log.info("Interrupted; shutting down")
    return 0


if __name__ == "__main__":
    sys.exit(main())
