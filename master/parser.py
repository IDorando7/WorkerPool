"""Parsing of Semrush ranking pages into ranked links.

The ranking page embeds its leaderboard as JSON-LD inside a single
``<script type="application/ld+json">`` tag. :func:`parse_ranked_links` reads
that structured data (no JavaScript execution, no browser) and returns the
``ItemList`` entries as :class:`~master.models.RankedLink` records ordered by
ascending rank.
"""

from __future__ import annotations

import json
from typing import Iterator

from bs4 import BeautifulSoup

from master.models import RankedLink


class ParseError(ValueError):
    """Raised when a ranking page yields no usable ItemList."""


def _iter_candidates(data: object) -> Iterator[dict]:
    """Yield candidate dicts that might be the ranking ``ItemList``.

    JSON-LD documents vary in shape: the parsed payload may be a dict holding a
    ``@graph`` array of nodes, a top-level list of nodes, or a single node dict.
    This yields the dicts worth inspecting from any of those shapes, including
    the payload dict itself.
    """
    if isinstance(data, dict):
        graph = data.get("@graph")
        if isinstance(graph, list):
            for item in graph:
                if isinstance(item, dict):
                    yield item
        yield data
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                yield item


def _find_item_list(data: object) -> dict | None:
    """Return the first ``ItemList`` candidate with a non-empty element list."""
    for candidate in _iter_candidates(data):
        if candidate.get("@type") != "ItemList":
            continue
        elements = candidate.get("itemListElement")
        if isinstance(elements, list) and elements:
            return candidate
    return None


def parse_ranked_links(html: str) -> list[RankedLink]:
    """Parse a Semrush ranking page and return ranked links in ascending position order.

    :param html: the raw HTML of a Semrush ranking page.
    :returns: the ranked links sorted by ascending ``position``.
    :raises ParseError: when the page has no JSON-LD script tag, the script
        contains invalid JSON, no ``ItemList`` is present, or no entry yields a
        usable ``position``/``url`` pair.
    """
    soup = BeautifulSoup(html, "html.parser")
    tag = soup.find("script", type="application/ld+json")
    if tag is None:
        raise ParseError("no <script type=\"application/ld+json\"> tag found")

    raw = tag.string or tag.get_text()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ParseError(f"invalid JSON-LD payload: {exc}") from exc

    item_list = _find_item_list(data)
    if item_list is None:
        raise ParseError("no ItemList with a non-empty itemListElement found")

    links: list[RankedLink] = []
    for element in item_list["itemListElement"]:
        if not isinstance(element, dict):
            continue
        try:
            position = int(element["position"])
        except (KeyError, TypeError, ValueError):
            continue
        url = element.get("url")
        if not isinstance(url, str) or not url:
            continue
        links.append(RankedLink(position=position, url=url))

    if not links:
        raise ParseError("ItemList yielded no usable entries")

    links.sort(key=lambda link: link.position)
    return links
