"""Tests for Semrush ranking-page parsing (master/parser.py).

These tests run fully offline: the "good page" case parses a saved fixture, and
the malformed/missing-ItemList cases use small inline HTML strings.

Validates: Requirements 9.1, 9.4, 3.2, 3.4, 3.5
"""

import json
from pathlib import Path

import pytest

from master.parser import ParseError, parse_ranked_links

FIXTURE = Path(__file__).parent / "fixtures" / "romania.html"


def _html_with_json_ld(payload: object) -> str:
    """Wrap a JSON-LD payload in a minimal HTML page with the expected script tag."""
    return (
        "<html><head>"
        '<script type="application/ld+json">'
        f"{json.dumps(payload)}"
        "</script>"
        "</head><body></body></html>"
    )


def test_fixture_parses_in_ascending_position_order():
    """The saved fixture yields ranked links sorted by ascending position."""
    html = FIXTURE.read_text(encoding="utf-8")

    links = parse_ranked_links(html)

    assert links, "expected a non-empty list of ranked links"
    assert links[0].position == 1
    positions = [link.position for link in links]
    assert positions == sorted(positions)
    assert all(isinstance(link.url, str) and link.url for link in links)


def test_entries_missing_url_or_position_are_skipped():
    """Malformed itemListElement entries are dropped without failing the parse."""
    payload = {
        "@graph": [
            {
                "@type": "ItemList",
                "itemListElement": [
                    {"position": 1, "url": "https://example.com"},
                    {"position": 2},  # missing url
                    {"url": "https://no-position.example"},  # missing position
                ],
            }
        ]
    }

    links = parse_ranked_links(_html_with_json_ld(payload))

    assert len(links) == 1
    assert links[0].position == 1
    assert links[0].url == "https://example.com"


def test_html_without_item_list_raises_parse_error():
    """HTML with no ItemList (and no JSON-LD at all) raises ParseError."""
    with pytest.raises(ParseError):
        parse_ranked_links("<html><body>no ld+json here</body></html>")


def test_invalid_json_in_script_tag_raises_parse_error():
    """A JSON-LD script tag with malformed JSON raises ParseError."""
    html = (
        "<html><head>"
        '<script type="application/ld+json">{ this is not json }</script>'
        "</head><body></body></html>"
    )

    with pytest.raises(ParseError):
        parse_ranked_links(html)
