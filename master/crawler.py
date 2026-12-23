"""Orchestration of the master crawler.

:func:`run_crawl` ties the leaf helpers together: for each requested country it
fetches the ranking page via a :class:`~master.pagesource.PageSource`, parses it
into ranked links, keeps the top ``N``, and builds Phase 1 task messages in
memory. One country's failure is logged and skipped so the rest of the run
continues. No Redis enqueue (Phase 3) and no page download (Phase 4) happen
here.
"""

from __future__ import annotations

import logging

from common.messages import MessageValidationError, build_message
from master.config import CrawlerConfig
from master.models import CountryOutcome, CrawlResult, RankedLink
from master.pagesource import PageSource, PageSourceError
from master.parser import ParseError, parse_ranked_links
from master.paths import disk_path_for


def select_top(links: list[RankedLink], count: int) -> list[RankedLink]:
    """Return the first ``count`` ranked links.

    The links are already ordered by ascending position (as produced by
    :func:`~master.parser.parse_ranked_links`), so this is a simple prefix:
    ``links[:count]``. When fewer than ``count`` links are available, all of
    them are returned.
    """
    return links[:count]


def build_tasks_for_country(
    country: str, links: list[RankedLink], out_base: str
) -> tuple[list[dict], int]:
    """Turn ranked links into Phase 1 task messages.

    For each link a deterministic ``disk_path`` is generated with
    :func:`~master.paths.disk_path_for` and a task message is built with
    :func:`common.messages.build_message`. A link whose message fails validation
    is skipped and logged rather than aborting the whole country.

    :param country: the country code the links belong to (used in the path).
    :param links: the ranked links to build messages for.
    :param out_base: the base output directory for generated disk paths.
    :returns: a ``(tasks, skipped)`` tuple of the built messages and the count
        of links skipped due to validation errors.
    """
    log = logging.getLogger("master")
    tasks: list[dict] = []
    skipped = 0
    for link in links:
        path = disk_path_for(out_base, country, link.position, link.url)
        try:
            message = build_message(link.url, path)
        except MessageValidationError as exc:
            skipped += 1
            log.warning(
                "country %s: skipping link at position %d (%s): %s",
                country,
                link.position,
                link.url,
                exc,
            )
            continue
        tasks.append(message)
        log.debug(
            "country %s: task %d -> link %s, disk_path %s",
            country,
            link.position,
            message["link"],
            message["disk_path"],
        )
    return tasks, skipped


def run_crawl(
    config: CrawlerConfig, source: PageSource, log: logging.Logger
) -> CrawlResult:
    """Crawl every requested country and accumulate the result in memory.

    Countries are deduplicated preserving first-seen order. For each one the
    ranking page is fetched, parsed into ranked links, trimmed to ``top_n``, and
    turned into task messages. A :class:`~master.pagesource.PageSourceError` or
    :class:`~master.parser.ParseError` for one country is logged at error level
    and recorded as a failed :class:`~master.models.CountryOutcome`; the loop
    then continues with the next country.

    :param config: the resolved crawler configuration.
    :param source: the page source used to obtain each country's HTML.
    :param log: the logger to emit per-country and diagnostic messages on.
    :returns: a :class:`~master.models.CrawlResult` holding every task message
        and one outcome per processed country, both in country order.
    """
    result = CrawlResult()
    countries = list(dict.fromkeys(config.countries))

    for country in countries:
        try:
            html = source.fetch(country)
            links = parse_ranked_links(html)
        except (PageSourceError, ParseError) as exc:
            log.error("country %s failed: %s", country, exc)
            result.outcomes.append(
                CountryOutcome(
                    country=country, ok=False, task_count=0, error=str(exc)
                )
            )
            continue

        selected = select_top(links, config.top_n)
        if len(links) < config.top_n:
            log.info(
                "country %s: only %d links found (< %d)",
                country,
                len(links),
                config.top_n,
            )

        tasks, skipped = build_tasks_for_country(
            country, selected, config.out_base
        )
        result.tasks.extend(tasks)
        result.outcomes.append(
            CountryOutcome(country=country, ok=True, task_count=len(tasks))
        )
        log.info("country %s: produced %d tasks", country, len(tasks))

    return result
