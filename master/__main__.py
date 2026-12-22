"""Master entry point for the WorkerPool crawler.

Phase 2: load the crawler configuration, set up logging, build the configured
page source, run the crawl, and log a one-line summary. Returns 0 when at least
one country succeeds and non-zero when every country fails. No Redis enqueue
(Phase 3) and no page download (Phase 4). Runnable as ``python -m master``.
"""

from __future__ import annotations

from master.config import CrawlerConfig, load_crawler_config
from master.crawler import run_crawl
from master.pagesource import LivePageSource, LocalPageSource, PageSource
from common.logging_setup import setup_logging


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
    """Wire the crawler together and return a process exit code.

    Parses ``argv`` into a :class:`~master.config.CrawlerConfig`, configures
    logging, builds the page source, runs the crawl, and logs a summary of
    countries succeeded, failed, and total tasks produced. Returns ``0`` when at
    least one country succeeds and ``1`` when all fail.
    """
    config = load_crawler_config(argv)
    log = setup_logging("master", config.log_level)
    source = make_source(config)
    result = run_crawl(config, source, log)
    log.info(
        "Crawl summary: %d succeeded, %d failed, %d tasks",
        result.succeeded,
        result.failed,
        len(result.tasks),
    )
    return 0 if result.succeeded > 0 else 1


if __name__ == "__main__":
    import sys

    sys.exit(main())
