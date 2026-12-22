"""Value types produced by the master crawler.

These are plain dataclasses carrying no behaviour beyond two derived counts on
:class:`CrawlResult`. ``RankedLink`` and ``CountryOutcome`` are frozen because
they are immutable records; ``CrawlResult`` is mutable because ``run_crawl``
accumulates tasks and outcomes into it as it processes each country.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RankedLink:
    """One ranked site link extracted from a Semrush ItemList.

    :ivar position: 1-based rank from the ItemList.
    :ivar url: the ranked site URL, e.g. ``"https://google.com"``.
    """

    position: int
    url: str


@dataclass(frozen=True)
class CountryOutcome:
    """The result of processing a single country during a crawl.

    :ivar country: the country code that was processed.
    :ivar ok: whether the country was processed successfully.
    :ivar task_count: number of task messages produced (0 on failure).
    :ivar error: the reason the country failed, or ``None`` when ``ok`` is True.
    """

    country: str
    ok: bool
    task_count: int
    error: str | None = None


@dataclass
class CrawlResult:
    """The accumulated output of a crawl run.

    :ivar tasks: all task messages (Phase 1 format), in country order.
    :ivar outcomes: one :class:`CountryOutcome` per processed country, in order.
    """

    tasks: list[dict] = field(default_factory=list)
    outcomes: list[CountryOutcome] = field(default_factory=list)

    @property
    def succeeded(self) -> int:
        """Number of outcomes whose ``ok`` is True."""
        return sum(1 for outcome in self.outcomes if outcome.ok)

    @property
    def failed(self) -> int:
        """Number of outcomes whose ``ok`` is False."""
        return sum(1 for outcome in self.outcomes if not outcome.ok)
