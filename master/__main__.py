"""Master entry point for the WorkerPool crawler.

Phase 2 loads the crawler configuration, sets up logging, builds the configured
page source, runs the crawl, and logs a one-line summary. Phase 3 adds the
enqueue step: after the crawl, the master validates the Redis connection and
pushes each task message onto the configured queue with per-task retry, then
logs a per-run enqueue summary. ``--no-enqueue`` skips the push for debugging
with zero Redis contact. No page download yet (Phase 4). Runnable as
``python -m master``.
"""

from __future__ import annotations

from common.logging_setup import setup_logging
from common.queue import create_client, validate_connection
from master.config import CrawlerConfig, load_crawler_config, retry_policy_of
from master.crawler import run_crawl
from master.enqueue import enqueue_tasks
from master.pagesource import LivePageSource, LocalPageSource, PageSource


def make_source(config: CrawlerConfig) -> PageSource:
    """Build the page source selected by ``config.source``.

    Returns a :class:`~master.pagesource.LivePageSource` configured with the
    request timeout for ``"live"``, otherwise a
    :class:`~master.pagesource.LocalPageSource` rooted at ``config.local_dir``
    (the config loader guarantees ``local_dir`` is set when source is local).
    """
    if config.source == "live":
        return LivePageSource(timeout=config.http_timeout)
    return LocalPageSource(config.local_dir)


def main(argv: list[str] | None = None) -> int:
    """Wire the crawl and enqueue steps together and return an exit code.

    Parses ``argv`` into a :class:`~master.config.CrawlerConfig`, configures
    logging, builds the page source, runs the crawl, and logs a crawl summary.
    Then, unless ``--no-enqueue`` is set or the crawl produced no tasks,
    validates the Redis connection (failing fast with a non-zero exit if it is
    unreachable), pushes every task with per-task retry via
    :func:`~master.enqueue.enqueue_tasks`, and logs an enqueue summary.

    Returns ``0`` only when the crawl had at least one success and no task
    failed persistently; otherwise ``1``. In dry-run mode (``--no-enqueue``) and
    when there are no tasks, the exit code follows the Phase 2 crawl rule alone
    and no Redis contact is made.
    """
    config = load_crawler_config(argv)
    log = setup_logging(
        "master",
        config.log_level,
        log_format=config.log_format,
        log_file=config.log_file,
        logs_dir=config.logs_dir,
    )
    source = make_source(config)
    result = run_crawl(config, source, log)
    log.info(
        "Crawl summary: %d succeeded, %d failed, %d tasks",
        result.succeeded,
        result.failed,
        len(result.tasks),
    )
    crawl_ok = result.succeeded > 0

    if config.no_enqueue:
        log.info(
            "Skipping enqueue (--no-enqueue); %d tasks not pushed",
            len(result.tasks),
        )
        return 0 if crawl_ok else 1

    if not result.tasks:
        log.info("Nothing to enqueue")
        return 0 if crawl_ok else 1

    client = create_client(config)
    try:
        validate_connection(client)
    except ConnectionError as exc:
        log.error("Redis connection failed: %s", exc)
        return 1
    log.info(
        "Redis connection OK; enqueueing %d tasks", len(result.tasks)
    )

    report = enqueue_tasks(
        client,
        config.queue_name,
        result.tasks,
        retry_policy_of(config),
        log,
    )
    log.info(
        "Enqueue summary: %d enqueued, %d failed (%d needed retries)",
        report.enqueued,
        report.failed,
        report.retried,
    )

    return 0 if (crawl_ok and report.all_ok) else 1


if __name__ == "__main__":
    import sys

    sys.exit(main())
