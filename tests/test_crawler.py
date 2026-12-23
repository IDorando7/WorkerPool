"""Integration tests for the master crawler orchestration and entry point.

These tests run fully offline. Live HTTP is never touched: a ``FakePageSource``
stands in for the network, and the ``main`` exit-code checks use the ``local``
source against the saved fixture directory.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from common.messages import MessageValidationError, validate_message
from master.__main__ import main
from master.config import CrawlerConfig
from master.crawler import run_crawl, select_top
from master.models import CountryOutcome, RankedLink
from master.pagesource import PageSourceError

FIXTURES_DIR = Path(__file__).parent / "fixtures"
GOOD_HTML = (FIXTURES_DIR / "romania.html").read_text(encoding="utf-8")


class FakePageSource:
    """In-memory :class:`~master.pagesource.PageSource` for tests.

    Maps a country code to canned HTML. A country whose value is ``None``
    raises :class:`~master.pagesource.PageSourceError` to simulate a source
    failure, while an unknown country also raises so the crawl can isolate it.
    """

    def __init__(self, pages: dict[str, str | None]) -> None:
        self._pages = pages

    def fetch(self, country: str) -> str:
        if country not in self._pages:
            raise PageSourceError(f"no canned page for country {country!r}")
        html = self._pages[country]
        if html is None:
            raise PageSourceError(f"source failed for country {country!r}")
        return html


def _config(countries: list[str], **overrides) -> CrawlerConfig:
    """Build a CrawlerConfig with sensible test defaults."""
    params = dict(
        countries=countries,
        source="local",
        local_dir=None,
        top_n=20,
        out_base="downloads",
        log_level="INFO",
        http_timeout=10.0,
    )
    params.update(overrides)
    return CrawlerConfig(**params)


def test_select_top_bounds() -> None:
    """select_top caps at the requested count and returns fewer when scarce."""
    many = [RankedLink(position=i, url=f"https://site{i}.com") for i in range(1, 26)]
    assert len(select_top(many, 20)) == 20

    few = [RankedLink(position=i, url=f"https://site{i}.com") for i in range(1, 6)]
    assert len(select_top(few, 20)) == 5


def test_run_crawl_isolates_failures() -> None:
    """A failing country is recorded without aborting the good ones."""
    source = FakePageSource({"romania": GOOD_HTML, "broken": None})
    config = _config(["romania", "broken"])

    result = run_crawl(config, source, logging.getLogger("test"))

    assert result.succeeded == 1
    assert result.failed == 1

    good = [o for o in result.outcomes if o.country == "romania"]
    bad = [o for o in result.outcomes if o.country == "broken"]
    assert len(good) == 1 and good[0].ok is True
    assert good[0].task_count == 20
    assert len([o for o in result.outcomes if not o.ok]) == 1
    assert len(bad) == 1
    assert isinstance(bad[0], CountryOutcome)
    assert bad[0].ok is False

    # Tasks only come from the good country.
    assert len(result.tasks) == 20


def test_all_tasks_are_valid_messages() -> None:
    """Every produced task is a valid Phase 1 message with non-empty fields."""
    source = FakePageSource({"romania": GOOD_HTML})
    config = _config(["romania"])

    result = run_crawl(config, source, logging.getLogger("test"))

    assert result.tasks, "expected a successful run to produce tasks"
    for task in result.tasks:
        try:
            validate_message(task)
        except MessageValidationError as exc:  # pragma: no cover - failure path
            pytest.fail(f"task failed validation: {task!r} ({exc})")
        assert task["link"]
        assert task["disk_path"]


def test_main_exit_codes() -> None:
    """main returns 0 when a country succeeds and non-zero when all fail.

    Uses ``--no-enqueue`` so the exit code reflects the Phase 2 crawl rule
    alone, with no Redis contact (the Phase 3 enqueue path is covered by the
    end-to-end tests in ``tests/test_master_enqueue.py``).
    """
    local_dir = str(FIXTURES_DIR)

    ok = main(
        [
            "--source", "local", "--local-dir", local_dir,
            "--country", "romania", "--no-enqueue",
        ]
    )
    assert ok == 0

    fail = main(
        [
            "--source", "local", "--local-dir", local_dir,
            "--country", "doesnotexist", "--no-enqueue",
        ]
    )
    assert fail != 0
