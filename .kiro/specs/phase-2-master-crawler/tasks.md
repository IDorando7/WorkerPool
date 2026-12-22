# Implementation Plan — Phase 2: Master Crawler for Semrush Country Pages

## Overview

These tasks implement the master crawler described in `design.md`: for each requested country,
obtain the Semrush ranking page, parse its JSON-LD `ItemList` into ranked links, keep the top
20, generate a deterministic `disk_path` per link, and build Phase 1 task messages in memory.
No Redis enqueue (Phase 3) and no page download (Phase 4).

Build order is bottom-up: leaf helpers first (`models`, `paths`, `parser`, `pagesource`), then
the `crawler` orchestration and `config` that depend on them, then the `__main__` entry point,
then integration tests and a final verification. Each code module is paired with offline tests
that never touch the network.

## Tasks

- [x] 1. Add data models in `master/models.py`
  - Define frozen dataclasses `RankedLink(position: int, url: str)` and `CountryOutcome(country, ok, task_count, error=None)`.
  - Define `CrawlResult(tasks: list[dict], outcomes: list[CountryOutcome])` with `succeeded` and `failed` properties counting outcomes by `ok`.
  - Add type hints and docstrings on each class.
  - _Requirements: 5.6, 6.2, 7.4_

- [x] 2. Implement disk-path generation in `master/paths.py`
  - Implement `host_of(url)` using `urllib.parse.urlparse`: lowercase host, strip a leading `www.`, and slugify to a filesystem-safe string when there is no host.
  - Implement `disk_path_for(out_base, country, position, url)` returning `{out_base}/{country}/{position:02d}_{host}.html`.
  - _Requirements: 5.1, 5.2, 5.3_

- [x] 3. Write path tests in `tests/test_paths.py`
  - Assert `disk_path_for("downloads", "ro", 1, "https://google.com") == "downloads/ro/01_google.com.html"`.
  - Assert determinism: identical inputs produce identical output across repeated calls.
  - Assert `host_of` strips scheme and a leading `www.`, and that every path starts with `out_base` + country segment.
  - Run with `pytest`.
  - _Requirements: 9.3, 5.1, 5.2, 5.3_

- [x] 4. Implement ranking-page parsing in `master/parser.py`
  - Define `ParseError(ValueError)`.
  - Implement `parse_ranked_links(html)`: use `BeautifulSoup(html, "html.parser")` (no lxml) to find `<script type="application/ld+json">`, `json.loads` it, and iterate candidate dicts from `@graph`, a top-level list, or the dict itself.
  - Select the `@type == "ItemList"` candidate with a non-empty `itemListElement`; read each entry's `position` (coerce to int) and `url` (non-empty str); skip malformed entries; return `RankedLink`s sorted by ascending `position`.
  - Raise `ParseError` when no script tag, invalid JSON, no `ItemList`, or zero usable entries. Do not execute JavaScript.
  - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5_

- [x] 5. Write parser tests in `tests/test_parser.py` using the saved fixture
  - Parse `tests/fixtures/semrush_romania.html`; assert links come back in ascending `position` order and the first position is 1.
  - Assert an `itemListElement` entry missing `url` or `position` is skipped without failing the parse.
  - Assert HTML with no `ItemList` (a small inline string) raises `ParseError`.
  - Run with `pytest`; no network access.
  - _Requirements: 9.1, 9.4, 3.2, 3.4, 3.5_

- [x] 6. Implement page sources in `master/pagesource.py`
  - Define `PageSourceError(Exception)` and the `RANKING_URL` template `https://www.semrush.com/trending-websites/{country}/all`.
  - Implement `LivePageSource` (GET with `requests`, configurable timeout): return response text on 2xx; raise `PageSourceError` on non-2xx status or any `requests` exception.
  - Implement `LocalPageSource(directory)`: read `{directory}/{country}.html` as UTF-8; raise `PageSourceError` on `OSError`.
  - Validate the country code against `[a-z0-9-]` before using it in a URL or file path.
  - _Requirements: 2.1, 2.2, 2.4, 2.5_

- [x] 7. Implement crawler orchestration in `master/crawler.py`
  - Implement `select_top(links, count)` returning the first `count` links (already position-ordered).
  - Implement `build_tasks_for_country(country, links, out_base)`: for each link call `disk_path_for` then `common.messages.build_message`; skip and log any link whose message fails validation; return `(tasks, skipped)`.
  - Implement `run_crawl(config, source, log)`: deduplicate countries preserving order; per country fetch → `parse_ranked_links` → `select_top` → build tasks; catch `PageSourceError` and `ParseError`, log at error, record a failed `CountryOutcome`, and continue; accumulate into a `CrawlResult`. Log per-country success counts and a note when fewer than `top_n` links are found.
  - _Requirements: 1.3, 1.4, 4.1, 4.2, 4.3, 5.4, 5.5, 5.6, 6.1, 6.2, 7.2, 7.3_

- [x] 8. Implement crawler configuration in `master/config.py`
  - Define `CrawlerConfig` and defaults `DEFAULT_TOP_N=20`, `DEFAULT_OUT_BASE="downloads"`, `DEFAULT_SOURCE="live"`.
  - Implement `load_crawler_config(argv)`: extend `common.config.build_arg_parser` with `--country` (repeatable/comma-separated, at least one required), `--source {live,local}`, `--local-dir`, `--top-n` (default 20), `--out-base` (default `downloads`); reuse the inherited `--log-level`.
  - Error out non-zero when no country is given and when `--source local` is set without `--local-dir`.
  - _Requirements: 1.1, 1.2, 8.2_

- [x] 9. Replace the master entry point `master/__main__.py`
  - Replace the Phase 1 connectivity demo: `load_crawler_config` → `setup_logging("master", ...)` → `make_source(config)` (Live or Local) → `run_crawl`.
  - Log a summary line with counts of countries succeeded, failed, and total tasks produced.
  - Return 0 when at least one country succeeds, non-zero when all fail. Keep it runnable as `python -m master`.
  - _Requirements: 4.3, 6.3, 6.4, 7.1, 7.4, 8.1, 8.3, 8.4_

- [x] 10. Write crawler integration tests in `tests/test_crawler.py`
  - Add a `FakePageSource` returning canned HTML per country (reuse the fixture for a good country).
  - Assert `select_top` returns at most 20 and fewer when the source yields fewer.
  - Assert a multi-country run where one country's source raises `PageSourceError` produces tasks for the good countries and a failed `CountryOutcome` for the bad one, without crashing.
  - Assert every produced task validates as a Phase 1 message.
  - Assert `main([...])` returns 0 when ≥1 country succeeds (using the fixture dir as a `local` source) and non-zero when all fail.
  - Run with `pytest`; no network access.
  - _Requirements: 9.2, 9.4, 9.5, 6.3, 6.4_

- [x] 11. Verify the full Phase 2 functional output
  - Run `pytest` and confirm all Phase 1 and Phase 2 tests pass with no live network.
  - Confirm `python -m master --help` prints usage for all flags and exits 0, and that an invalid flag and a missing `--country` both exit non-zero.
  - Confirm a local-source run against `tests/fixtures/` (e.g. `--source local --local-dir tests/fixtures --country romania`) logs a summary and produces 20 tasks.
  - _Requirements: 9.5, 8.3, 8.4, 4.1, 7.4_

## Task Dependency Graph

```
1 (models) ──┬─▶ 4 (parser) ──▶ 5 (parser tests)
             ├─▶ 7 (crawler)
             └─▶ 8 (config)

2 (paths) ───┬─▶ 3 (path tests)
             └─▶ 7 (crawler)

6 (pagesource) ─▶ 7 (crawler)

7 (crawler) + 8 (config) ─▶ 9 (__main__) ─▶ 10 (integration tests) ─▶ 11 (verify)
```

Dependencies:
- **1** (models), **2** (paths), **6** (pagesource) have no in-plan dependencies.
- **3** (path tests) depends on **2**.
- **4** (parser) depends on **1** (uses `RankedLink`).
- **5** (parser tests) depends on **4** and the fixture.
- **7** (crawler) depends on **1, 2, 4, 6** and `common/messages.py`.
- **8** (config) depends on **1** and `common/config.py`.
- **9** (`__main__`) depends on **7, 8** and `common/logging_setup.py`.
- **10** (integration tests) depends on **7, 8, 9** and the fixture.
- **11** (verify) depends on **9** and **10**.

```json
{
  "tasks": {
    "1":  { "dependsOn": [] },
    "2":  { "dependsOn": [] },
    "3":  { "dependsOn": ["2"] },
    "4":  { "dependsOn": ["1"] },
    "5":  { "dependsOn": ["4"] },
    "6":  { "dependsOn": [] },
    "7":  { "dependsOn": ["1", "2", "4", "6"] },
    "8":  { "dependsOn": ["1"] },
    "9":  { "dependsOn": ["7", "8"] },
    "10": { "dependsOn": ["7", "8", "9"] },
    "11": { "dependsOn": ["9", "10"] }
  },
  "waves": [
    { "id": 0, "tasks": ["1", "2", "6"] },
    { "id": 1, "tasks": ["3", "4", "8"] },
    { "id": 2, "tasks": ["5", "7"] },
    { "id": 3, "tasks": ["9"] },
    { "id": 4, "tasks": ["10"] },
    { "id": 5, "tasks": ["11"] }
  ]
}
```

## Notes

- **No lxml:** parsing uses `BeautifulSoup(html, "html.parser")` only; `requests` and
  `beautifulsoup4` are already declared in `requirements.txt` from Phase 1.
- **Offline tests:** all tests run without network. Live HTTP is exercised only through a fake
  `PageSource`. The saved page `tests/fixtures/semrush_romania.html` backs the parser and
  integration tests; `LocalPageSource` resolves `{dir}/{country}.html`, so the `--country`
  used with `--local-dir tests/fixtures` is `romania`.
- **Replaces Phase 1 demo:** task 9 overwrites `master/__main__.py`; the enqueue/dequeue
  connectivity demo is intentionally removed. Enqueueing `CrawlResult.tasks` is Phase 3.
- **Confirmed decisions:** `disk_path` = `downloads/{country}/{NN}_{host}.html`; replace the
  Phase 1 `__main__`; BeautifulSoup `html.parser` (no lxml).
