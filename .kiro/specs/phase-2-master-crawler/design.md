# Design Document — Phase 2: Master Crawler for Semrush Country Pages

## Overview

Phase 2 implements the master crawler. For each requested country it obtains the Semrush
"Top websites" ranking page, parses the embedded JSON-LD to extract ranked site links in
rank order, keeps the top N (default 20), generates a deterministic `disk_path` per link,
and builds Phase 1 task messages in memory. It does **not** enqueue to Redis (Phase 3) and
does **not** download the ranked pages (Phase 4).

The design keeps the same shape as Phase 1: small, independently testable functions; the
crawler logic lives in `master/`; shared helpers (`messages`, `logging_setup`, `config`)
come from `common/`. The only new runtime dependencies used are `requests` (live fetch) and
`beautifulsoup4` (HTML parsing) — both already declared in `requirements.txt` since Phase 1.

### Why JSON-LD instead of the HTML table

Analysis of three saved pages (Romania, France, Germany) showed:
- The visible ranking table uses per-build **obfuscated CSS class names** (e.g.
  `fxHQsTJclG3GlqqWv9JL`) that change between builds — an unstable parsing target.
- Every page embeds exactly one `<script type="application/ld+json">` block. It is a dict
  with a `@graph` array; one entry has `@type == "ItemList"` and holds
  `itemListElement`: a list of `{"@type": "ListItem", "position": <int>, "url": <str>}`,
  100 entries in ascending rank order.

Parsing the `ItemList` is therefore stable and simple: find the `<script>` tag with
BeautifulSoup, `json.loads` it, walk `@graph` to the `ItemList`, read `position` + `url`.
This directly satisfies Requirement 3.

### Design principles
- **Stable contract over volatile markup:** parse structured JSON-LD, not styled HTML.
- **Pluggable page source:** one `PageSource` seam so live HTTP and local files share the
  same crawl path and tests run offline.
- **Per-country isolation:** one country's failure is logged and skipped; the run continues.
- **Reuse Phase 1:** task messages via `common/messages.build_message`; logging via
  `common/logging_setup.setup_logging("master", ...)`.
- **Functions over frameworks:** plain functions and small dataclasses, consistent with Phase 1.

## Architecture

```
                 CLI flags (countries, source, count, out-dir, log level)
                                     │
                                     ▼
                       master.config.load_crawler_config()
                                     │  CrawlerConfig
                                     ▼
                         master.crawler.run_crawl()
                                     │  for each country (deduped, in order)
                     ┌───────────────┼────────────────────────────┐
                     ▼               ▼                             ▼
            PageSource.fetch   parse_ranked_links         build_tasks_for_country
            (live | local)     (BeautifulSoup+json)       (disk_path + message)
                     │               │                             │
            raw HTML str      [RankedLink(position,url)]    [task message dict]
                                     │
                                     ▼
                         CrawlResult (tasks + per-country outcomes)
                                     │
                                     ▼
                           master.__main__  → log summary, exit code
                                     │
                              (Phase 3 will enqueue these)
```

Data flow per run:
1. `load_crawler_config()` parses CLI into a `CrawlerConfig` (reusing the Phase 1 parser for
   shared flags like `--log-level`).
2. `run_crawl()` deduplicates the country list preserving order, then for each country:
   a. `PageSource.fetch(country)` returns the ranking page HTML (or raises `PageSourceError`).
   b. `parse_ranked_links(html)` returns `RankedLink`s ordered by ascending `position`
      (or raises `ParseError`).
   c. `select_top(links, count)` keeps the first `count`.
   d. `build_tasks_for_country(country, links, out_base)` turns each link into a task message.
3. Failures for a country are caught, logged, recorded; the loop continues.
4. `run_crawl()` returns a `CrawlResult`; `__main__` logs the summary and picks the exit code.

## Data Models

All new value types live in `master/models.py`. They are plain dataclasses, mirroring Phase 1's
frozen `Config`, and carry no behavior beyond two derived counts on `CrawlResult`.

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class RankedLink:
    position: int   # 1-based rank from the ItemList
    url: str        # the ranked site URL, e.g. "https://google.com"

@dataclass(frozen=True)
class CountryOutcome:
    country: str
    ok: bool
    task_count: int          # messages produced (0 on failure)
    error: str | None = None # reason when ok is False

@dataclass
class CrawlResult:
    tasks: list[dict]                 # all task messages (Phase 1 format), in country order
    outcomes: list[CountryOutcome]    # one per processed country, in order

    @property
    def succeeded(self) -> int: ...   # count of outcomes with ok is True
    @property
    def failed(self) -> int: ...      # count of outcomes with ok is False
```

| Model | Fields | Produced by | Consumed by |
|---|---|---|---|
| `RankedLink` | `position: int`, `url: str` | `parse_ranked_links` | `select_top`, `build_tasks_for_country` |
| `CountryOutcome` | `country`, `ok`, `task_count`, `error` | `run_crawl` (per country) | summary log in `__main__` |
| `CrawlResult` | `tasks: list[dict]`, `outcomes: list[CountryOutcome]` | `run_crawl` | `__main__` summary; Phase 3 enqueue |
| Task message | `{"link": str, "disk_path": str}` (+ optional extra keys) | `common.messages.build_message` | Phase 3 (`enqueue`) |

The **task message** is the Phase 1 contract (`common/messages.py`), unchanged: `link` and
`disk_path` as non-empty strings, with unknown keys preserved. Phase 2 produces these messages
only in memory; `CrawlResult.tasks` is the list Phase 3 will enqueue.

Rationale: plain dataclasses mirror Phase 1's `Config`. Keeping `tasks` and `outcomes` separate
on `CrawlResult` makes both the summary log and the future enqueue step trivial.

## Components and interfaces

New code lives under `master/`. Signatures below are the Phase 2 contract. The `RankedLink`,
`CountryOutcome`, and `CrawlResult` types are defined in the Data Models section above.

### `master/parser.py` — HTML → ranked links

```python
class ParseError(ValueError):
    """Raised when a ranking page yields no usable ItemList."""

def parse_ranked_links(html: str) -> list[RankedLink]:
    """Parse a Semrush ranking page and return ranked links in ascending position order.

    Finds the <script type="application/ld+json"> block with BeautifulSoup, json.loads it,
    locates the object in @graph with @type == "ItemList", and reads each itemListElement's
    'position' and 'url'. Entries missing 'url' or 'position' are skipped. Raises ParseError
    when no ItemList with at least one usable entry is found.
    """
```

Behavior details (Req 3):
- Use `BeautifulSoup(html, "html.parser")` (stdlib parser, no extra dependency) and
  `soup.find("script", type="application/ld+json")`.
- The JSON-LD root is a dict with `@graph`; also tolerate a bare list or a bare `ItemList`
  dict (defensive: `_iter_candidates(data)` yields dicts from `@graph`, from a top-level
  list, or the dict itself).
- Select the candidate whose `@type == "ItemList"` and that has a non-empty
  `itemListElement`.
- For each element, read `position` (coerce to `int`) and `url` (non-empty `str`); skip
  malformed entries (Req 3.4). Sort the survivors by `position` ascending (Req 3.2).
- If no script tag, invalid JSON, no `ItemList`, or zero usable entries → raise `ParseError`
  (Req 3.3). No JavaScript execution anywhere (Req 3.5).

### `master/pagesource.py` — where HTML comes from

```python
class PageSourceError(Exception):
    """Raised when a ranking page cannot be obtained for a country."""

RANKING_URL = "https://www.semrush.com/trending-websites/{country}/all"

class PageSource(Protocol):
    def fetch(self, country: str) -> str: ...

class LivePageSource:
    def __init__(self, timeout: float = 10.0, session: requests.Session | None = None): ...
    def fetch(self, country: str) -> str:
        """HTTP GET RANKING_URL.format(country=country); return response text.
        Raise PageSourceError on non-2xx status or any requests exception."""

class LocalPageSource:
    def __init__(self, directory: str): ...
    def fetch(self, country: str) -> str:
        """Read '{directory}/{country}.html' as UTF-8 and return it.
        Raise PageSourceError when the file is missing or unreadable."""
```

Rationale (Req 2): a tiny `Protocol` seam lets the crawl loop stay identical for both modes
and lets tests inject a fake source. `LivePageSource` wraps `requests` and converts transport
problems and non-success statuses into `PageSourceError` so the crawl loop has one failure
type to catch (Req 2.4). `LocalPageSource` resolves `{directory}/{country}.html` and converts
`OSError` into `PageSourceError` (Req 2.5). A country code is used verbatim in the URL path and
the file name; it is validated to contain only `[a-z0-9-]` before use so it cannot traverse
directories or distort the URL.

### `master/paths.py` — deterministic disk paths

```python
def host_of(url: str) -> str:
    """Return the lowercased host of url, without 'www.', using urllib.parse.
    Falls back to a filesystem-safe slug of the whole url if there is no host."""

def disk_path_for(out_base: str, country: str, position: int, url: str) -> str:
    """Return a deterministic path:
        {out_base}/{country}/{position:02d}_{host}.html
    e.g. out_base='downloads', country='ro', position=1, url='https://google.com'
         -> 'downloads/ro/01_google.com.html'
    """
```

Rationale (Req 5.1–5.3): the path is a pure function of `(out_base, country, position, url)`,
so re-running with the same inputs yields the same path (determinism, Req 5.3). The rank prefix
(`01_`, `02_`, …) keeps files sorted by rank and unique within a country even if two entries
share a host. `host_of` uses `urllib.parse.urlparse` and strips a leading `www.`; a host that
would contain path separators is slugified to stay filesystem-safe.

### `master/crawler.py` — the orchestration

```python
def build_tasks_for_country(
    country: str, links: list[RankedLink], out_base: str
) -> tuple[list[dict], int]:
    """Turn ranked links into Phase 1 task messages.
    For each link: disk_path_for(...) then common.messages.build_message(url, path).
    A link whose message fails validation is skipped and logged; returns (tasks, skipped)."""

def select_top(links: list[RankedLink], count: int) -> list[RankedLink]:
    """Return the first `count` links (already position-ordered)."""

def run_crawl(config: CrawlerConfig, source: PageSource, log: logging.Logger) -> CrawlResult:
    """For each deduplicated country in order: fetch → parse → select_top → build tasks.
    Catch PageSourceError and ParseError per country, log at error, record a failed
    CountryOutcome, and continue. Accumulate tasks and outcomes into a CrawlResult."""
```

Behavior (Req 4, 5, 6, 7):
- Deduplicate countries preserving first-seen order (Req 1.3, 1.4).
- `select_top` keeps at most `count`; when fewer links exist, all are kept and the count is
  logged (Req 4.1, 4.2).
- Each successful country logs its code and task count (Req 7.2); each failure logs the code
  and reason at error level (Req 7.3).
- `build_message` validation errors cause that single link to be skipped and logged, not the
  whole country to fail (Req 5.5).
- Tasks are returned in memory only — no Redis (Req 5.6).

### `master/config.py` — crawler configuration

```python
from dataclasses import dataclass

DEFAULT_TOP_N = 20
DEFAULT_OUT_BASE = "downloads"
DEFAULT_SOURCE = "live"

@dataclass(frozen=True)
class CrawlerConfig:
    countries: list[str]
    source: str          # "live" | "local"
    local_dir: str | None
    top_n: int           # default 20
    out_base: str        # default "downloads"
    log_level: str       # default "INFO" (from the Phase 1 shared parser)
    http_timeout: float  # default 10.0

def load_crawler_config(argv: list[str] | None = None) -> CrawlerConfig:
    """Extend the Phase 1 shared parser (common.config.build_arg_parser) with crawler flags
    and return a CrawlerConfig."""
```

Flags (Req 8.2): `--country` (repeatable, or comma-separated; at least one required),
`--source {live,local}`, `--local-dir DIR` (required when `--source local`),
`--top-n N` (default 20), `--out-base DIR` (default `downloads`), plus `--log-level` inherited
from the shared parser. Reusing `common.config.build_arg_parser` keeps shared option names and
help consistent with Phase 1 (Req 8.2).

### `master/__main__.py` — entry point

```python
def main(argv=None) -> int:
    config = load_crawler_config(argv)
    log = setup_logging("master", config.log_level)
    source = make_source(config)          # LivePageSource or LocalPageSource
    result = run_crawl(config, source, log)
    log.info(
        "Crawl summary: %d succeeded, %d failed, %d tasks",
        result.succeeded, result.failed, len(result.tasks),
    )
    return 0 if result.succeeded > 0 else 1
```

Runnable as `python -m master`. Exit code is 0 when at least one country succeeds, non-zero
when all fail (Req 6.3, 6.4). `--help`/invalid flags are handled by `argparse` (Req 8.3, 8.4).
No enqueue and no download in Phase 2.

Note: this replaces the Phase 1 connectivity-demo `__main__`. The Phase 1 enqueue demo is no
longer needed now that the crawler is the master's real job; Phase 3 will add the enqueue step
on top of `CrawlResult`.

## Project layout (additions)

```
master/
├── __init__.py
├── __main__.py        # replaced: runs the crawler
├── config.py          # CrawlerConfig + load_crawler_config (extends common parser)
├── models.py          # RankedLink, CountryOutcome, CrawlResult
├── pagesource.py      # PageSource protocol, LivePageSource, LocalPageSource, PageSourceError
├── parser.py          # parse_ranked_links, ParseError
├── paths.py           # host_of, disk_path_for
└── crawler.py         # run_crawl, select_top, build_tasks_for_country
tests/
├── fixtures/
│   └── semrush_romania.html   # saved page for offline parser tests
├── test_parser.py
├── test_paths.py
└── test_crawler.py
```

`common/` is unchanged. `requests` and `beautifulsoup4` (declared in Phase 1) are now actually
imported.

## Error handling

| Situation | Handling | Requirement |
|---|---|---|
| No `--country` given | `argparse` error, exit non-zero | 1.2, 8.4 |
| Duplicate countries | deduplicated, processed once, order preserved | 1.3, 1.4 |
| Live HTTP non-2xx or network error | `LivePageSource.fetch` raises `PageSourceError`; crawl loop logs + skips country | 2.4, 6.1 |
| Local file missing/unreadable | `LocalPageSource.fetch` raises `PageSourceError`; loop logs + skips | 2.5, 6.1 |
| No JSON-LD `ItemList` / invalid JSON | `parse_ranked_links` raises `ParseError`; loop logs + skips country | 3.3, 6.1 |
| Individual ItemList entry missing url/position | entry skipped, parsing continues | 3.4 |
| Fewer than N links | keep all available, log the count | 4.2 |
| A link fails `build_message` validation | skip that link, log, continue the country | 5.5 |
| Every country fails | finish without crashing, exit non-zero | 6.3 |
| At least one country succeeds | exit 0 | 6.4 |
| `--help` / invalid flag | `argparse` prints usage/error, exits 0 / non-zero | 8.3, 8.4 |

No retry on failed fetches in Phase 2 (retry is Phase 3 for enqueue and Phase 5 for downloads).

## Correctness properties

These properties are the testable backbone of the crawler and map directly to the acceptance
criteria. They are validated by the tests below.

1. **Rank order** — `parse_ranked_links` output is sorted by strictly ascending `position`,
   and positions are the ItemList positions. (Req 3.2)
2. **Top-N bound** — `len(select_top(links, n)) == min(n, len(links))`, and the result is a
   prefix of the input in order. (Req 4.1, 4.2)
3. **Disk-path determinism** — `disk_path_for` is a pure function: equal inputs give equal
   outputs, and every path starts with `out_base` + country segment. (Req 5.1–5.3)
4. **Message validity** — every task in `CrawlResult.tasks` is a valid Phase 1 message
   (`link` and `disk_path` non-empty strings), because each is built via
   `common.messages.build_message`. (Req 5.4)
5. **Per-country isolation** — a country that raises `PageSourceError` or `ParseError`
   produces a failed `CountryOutcome` and contributes zero tasks, while other countries are
   unaffected. (Req 6.1, 6.2)
6. **Exit-code rule** — `main` returns 0 iff at least one country succeeded, else non-zero.
   (Req 6.3, 6.4)

## Testing strategy

Tests use `pytest`, run offline, and never touch the network (Req 9.5). Live HTTP is exercised
only through a fake `PageSource`, never against the real site.

- **`tests/test_parser.py`** (against `tests/fixtures/semrush_romania.html`)
  - Extracts ranked links in ascending `position` order; first link position is 1. (Req 9.1)
  - An entry missing `url`/`position` is skipped without failing the parse. (Req 3.4)
  - HTML with no `ItemList` (a tiny inline string) raises `ParseError`. (Req 9.4)
- **`tests/test_paths.py`**
  - `disk_path_for` is deterministic for repeated identical inputs. (Req 9.3)
  - `host_of` strips scheme and `www.`; path uses the `{position:02d}_{host}.html` shape.
- **`tests/test_crawler.py`** (with a `FakePageSource` returning canned HTML per country)
  - `select_top` returns at most 20 and fewer when the source yields fewer. (Req 9.2)
  - A multi-country run where one country's source raises `PageSourceError` yields tasks for
    the good countries and a failed `CountryOutcome` for the bad one. (Req 9.4, Req 6)
  - Every produced task validates as a Phase 1 message.
  - `main([...])` returns 0 when ≥1 country succeeds and non-zero when all fail (via a fake
    source), using the fixture directory as a `local` source.

A reusable fixture provides the parsed fixture HTML and a `FakePageSource`.

## Design decisions and rationale

- **Parse JSON-LD, not the table.** The structured block is stable across builds; the visible
  table's class names are obfuscated and volatile. This is the single most important decision
  for a robust, defensible parser.
- **`PageSource` protocol with two implementations.** Keeps live/local selection out of the
  crawl loop and makes the whole pipeline testable offline with a fake. Minimal surface — one
  method.
- **Rank-prefixed file names.** `{position:02d}_{host}.html` keeps files rank-sorted and avoids
  collisions when two ranks resolve to the same host, while staying human-readable.
- **Per-country try/except in one place.** Centralizing failure handling in `run_crawl` keeps
  every other function free to raise naturally, matching Phase 1's "fail fast, caller logs"
  style.
- **Reuse the Phase 1 parser and message builder.** No duplicated CLI or message logic; the
  crawler's tasks are, by construction, valid Phase 1 messages ready for Phase 3 to enqueue.
- **Replace the Phase 1 `__main__` demo.** The connectivity demo has served its purpose; the
  master's real behavior is the crawl. Enqueueing the `CrawlResult` is deferred to Phase 3 as
  the requirements scope dictates.
