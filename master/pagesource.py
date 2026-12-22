"""Page sources for obtaining Semrush ranking-page HTML.

A :class:`PageSource` yields the raw HTML of a country's ranking page. Two
implementations are provided: :class:`LivePageSource` downloads the page over
HTTP with ``requests``, and :class:`LocalPageSource` reads a saved HTML file
from a directory. Both convert their native failures into
:class:`PageSourceError` so the crawl loop has a single error type to catch.

The country code is interpolated verbatim into a URL path and a file name, so
it is validated against ``[a-z0-9-]`` before use to prevent directory
traversal or a distorted URL.
"""

from __future__ import annotations

import os
import re
from typing import Protocol

import requests

RANKING_URL = "https://www.semrush.com/trending-websites/{country}/all"

_COUNTRY_RE = re.compile(r"^[a-z0-9-]+$")


class PageSourceError(Exception):
    """Raised when a ranking page cannot be obtained for a country."""


def validate_country(country: str) -> str:
    """Return ``country`` if it matches ``^[a-z0-9-]+$``, else raise.

    The country code is used in a URL path and a file name, so only lowercase
    letters, digits, and hyphens are allowed. Raises :class:`PageSourceError`
    with a clear message on any other value.
    """
    if not isinstance(country, str) or not _COUNTRY_RE.match(country):
        raise PageSourceError(
            f"invalid country code {country!r}: must match [a-z0-9-]"
        )
    return country


class PageSource(Protocol):
    """A source of ranking-page HTML keyed by country code."""

    def fetch(self, country: str) -> str:
        """Return the ranking-page HTML for ``country``."""
        ...


class LivePageSource:
    """Obtain ranking pages by HTTP GET against the live Semrush site."""

    def __init__(
        self, timeout: float = 10.0, session: requests.Session | None = None
    ) -> None:
        """Configure the request ``timeout`` and an optional reused ``session``."""
        self._timeout = timeout
        self._session = session

    def fetch(self, country: str) -> str:
        """HTTP GET ``RANKING_URL`` for ``country`` and return the response text.

        Raises :class:`PageSourceError` on a non-2xx status (including the
        status code) or on any ``requests`` transport error.
        """
        validate_country(country)
        url = RANKING_URL.format(country=country)
        getter = self._session.get if self._session is not None else requests.get
        try:
            response = getter(url, timeout=self._timeout)
        except requests.RequestException as exc:
            raise PageSourceError(
                f"request for country {country!r} failed: {exc}"
            ) from exc
        if not response.ok:
            raise PageSourceError(
                f"request for country {country!r} returned status "
                f"{response.status_code}"
            )
        return response.text


class LocalPageSource:
    """Obtain ranking pages by reading ``{directory}/{country}.html`` files."""

    def __init__(self, directory: str) -> None:
        """Store the ``directory`` that holds the saved ranking-page files."""
        self._directory = directory

    def fetch(self, country: str) -> str:
        """Read ``{directory}/{country}.html`` as UTF-8 and return its text.

        Raises :class:`PageSourceError` when the file is missing or unreadable.
        """
        validate_country(country)
        path = os.path.join(self._directory, f"{country}.html")
        try:
            with open(path, encoding="utf-8") as handle:
                return handle.read()
        except OSError as exc:
            raise PageSourceError(
                f"could not read local page for country {country!r} at {path!r}: {exc}"
            ) from exc
