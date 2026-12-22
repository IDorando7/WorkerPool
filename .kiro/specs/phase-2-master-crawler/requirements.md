# Requirements Document

## Introduction

Phase 2 implements the **master crawler** for Semrush country ranking pages. The master
takes a list of countries, obtains the Semrush "Top websites" ranking page for each,
parses the HTML (no browser, no JavaScript rendering), extracts the top 20 ranked site
links, and generates a disk storage path for each link. The functional output is a master
that gathers URLs and produces enqueue-ready task objects in memory.

This specification covers **Phase 2 only**. The crawler builds the in-memory list of task
messages using the Phase 1 message format (`common/messages.py`), but it does **not** push
them to Redis — reliable enqueueing with retry is Phase 3. It also does not download the
ranked pages themselves — that is Phase 4.

Analysis of three saved sample pages (Romania, France, Germany) established that each
Semrush ranking page embeds a machine-readable `application/ld+json` block containing a
schema.org `ItemList` with 100 ranked entries, each carrying a `position` and a `url`. The
visible HTML table uses per-build obfuscated CSS class names and is not a stable parsing
target. Phase 2 therefore parses the JSON-LD `ItemList`.

### In scope
- A country-list input provided via CLI.
- Obtaining each country's ranking page HTML, either by downloading it live with `requests`
  or by reading a saved local HTML file (selectable via CLI).
- Parsing the Semrush ranking page HTML with BeautifulSoup to locate the JSON-LD `ItemList`
  and extract ranked site URLs in rank order.
- Selecting the top 20 ranked links per country (or fewer when the page has fewer).
- Generating a deterministic `disk_path` for each ranked link.
- Building Phase 1 task messages (`link`, `disk_path`) in memory for each selected link.
- Per-country skip-and-continue error handling and structured logging.
- Tests that run offline against a saved HTML fixture.

### Out of scope (later phases — do not implement)
- Pushing task messages onto the Redis queue (Phase 3).
- Retry logic for enqueueing (Phase 3).
- Downloading the ranked pages' HTML and saving it to disk (Phase 4).
- Multiple-worker orchestration, scaling, and recovery (Phase 5).
- Monitoring dashboards and run summaries beyond basic per-run logging (Phase 6).

## Glossary
- **Master crawler:** the component in `master/` that, for each requested country, fetches a
  ranking page, parses it, and produces task messages. Referred to below as **the crawler**.
- **Country code:** a short identifier for a country as used in the Semrush ranking URL path
  (e.g. `ro`, `fr`, `de`).
- **Ranking page:** the Semrush "Top websites" HTML page for one country, located at
  `https://www.semrush.com/trending-websites/{country}/all`.
- **ItemList:** the schema.org `ItemList` object embedded in the ranking page's
  `application/ld+json` script block; its `itemListElement` entries each have an integer
  `position` and a string `url`.
- **Ranked link:** one `url` value extracted from the ItemList, representing a top site for
  that country.
- **Page source:** where the crawler obtains a ranking page's HTML — either a live HTTP
  download or a saved local HTML file.
- **Task message:** the Phase 1 JSON object (`link`, `disk_path`) built by `common/messages.py`.
- **Disk path:** the destination filesystem path recorded on a task message for the ranked
  link, to be used by a later phase when the page is downloaded.

## Requirements

### Requirement 1: Country list input
**User Story:** As an operator, I want to pass the list of countries on the command line, so that I control which country ranking pages the master processes in a run.

#### Acceptance Criteria
1. THE crawler SHALL accept a list of one or more country codes via a CLI argument.
2. WHEN no country code is provided, THEN THE crawler SHALL print an error and exit with a non-zero status.
3. WHEN the same country code is provided more than once, THEN THE crawler SHALL process that country only once.
4. THE crawler SHALL preserve the order of countries as given on the command line when producing results.

### Requirement 2: Page source selection
**User Story:** As an operator, I want to choose between downloading ranking pages live and reading saved local files, so that I can run the crawler against the real site or offline against fixtures.

#### Acceptance Criteria
1. WHERE live mode is selected, THE crawler SHALL obtain each country's ranking page by issuing an HTTP GET with `requests` to `https://www.semrush.com/trending-websites/{country}/all`.
2. WHERE local mode is selected, THE crawler SHALL read each country's ranking page from a local HTML file resolved from a configured directory and the country code.
3. THE crawler SHALL default to one documented page source when neither mode is explicitly selected.
4. IF a live HTTP request returns a non-success status or fails with a network error, THEN THE crawler SHALL treat that country as failed per Requirement 6 and SHALL NOT crash.
5. IF a local file for a country does not exist or cannot be read, THEN THE crawler SHALL treat that country as failed per Requirement 6 and SHALL NOT crash.

### Requirement 3: Ranking page parsing
**User Story:** As a developer, I want the ranking page parsed into an ordered list of ranked links, so that the master can select the top sites reliably without depending on volatile page styling.

#### Acceptance Criteria
1. THE crawler SHALL parse ranking page HTML with BeautifulSoup and locate the `application/ld+json` script block that contains a schema.org `ItemList` of ranked sites.
2. THE crawler SHALL read each `itemListElement` entry's `position` and `url` and produce ranked links ordered by ascending `position`.
3. IF the ranking page contains no parseable JSON-LD `ItemList` with ranked entries, THEN THE crawler SHALL treat that country as failed per Requirement 6.
4. IF an individual `itemListElement` entry is missing its `url` or `position`, THEN THE crawler SHALL skip that entry and continue with the remaining entries.
5. THE crawler SHALL NOT execute JavaScript or use a headless browser; parsing SHALL rely only on the delivered HTML.

### Requirement 4: Top-N link selection
**User Story:** As an operator, I want the top 20 ranked links per country, so that the master schedules the most relevant sites.

#### Acceptance Criteria
1. THE crawler SHALL select at most the first 20 ranked links per country in ascending rank order.
2. WHEN a country's ranking page yields fewer than 20 ranked links, THEN THE crawler SHALL select all available ranked links and SHALL log how many were found.
3. THE crawler SHALL use a configurable selection count whose documented default is 20.

### Requirement 5: Disk path generation and task-message assembly
**User Story:** As a developer, I want each ranked link turned into a Phase 1 task message with a deterministic disk path, so that later phases can enqueue and download it.

#### Acceptance Criteria
1. FOR each selected ranked link, THE crawler SHALL generate a deterministic `disk_path` derived from the country code, the link's rank, and the link's host.
2. THE crawler SHALL place every generated `disk_path` under a single configurable output base directory whose documented default is `downloads/`.
3. WHEN the same country and link are processed again with the same configuration, THEN THE crawler SHALL generate the same `disk_path` (determinism).
4. THE crawler SHALL build each task message using the Phase 1 helper in `common/messages.py` with the ranked link as `link` and the generated path as `disk_path`.
5. IF building a task message fails validation for a given ranked link, THEN THE crawler SHALL skip that link, log the validation error, and continue with the remaining links.
6. THE crawler SHALL return the assembled task messages in memory and SHALL NOT push them to the Redis queue in Phase 2.

### Requirement 6: Per-country failure handling
**User Story:** As an operator, I want one country's failure not to abort the whole run, so that the master still produces tasks for the countries that succeed.

#### Acceptance Criteria
1. IF obtaining or parsing a country's ranking page fails, THEN THE crawler SHALL log a clear error identifying the country and the cause, skip that country, and continue with the remaining countries.
2. WHILE processing the requested countries, THE crawler SHALL accumulate task messages only for the countries that succeed.
3. WHEN every requested country fails, THEN THE crawler SHALL complete without crashing and SHALL exit with a non-zero status.
4. WHEN at least one country succeeds, THEN THE crawler SHALL exit with status 0.

### Requirement 7: Logging and per-run summary
**User Story:** As an operator, I want structured logs and a summary of the run, so that I can see what the master gathered and diagnose failures.

#### Acceptance Criteria
1. THE crawler SHALL use the Phase 1 logging setup (`common/logging_setup.py`) with the `master` component identifier.
2. WHEN a country is processed successfully, THEN THE crawler SHALL log the country code and the number of task messages produced for it.
3. WHEN a country is skipped due to failure, THEN THE crawler SHALL log the country code and the reason at error level.
4. WHEN the run finishes, THEN THE crawler SHALL log a summary with the counts of countries succeeded, countries failed, and total task messages produced.

### Requirement 8: CLI entry point
**User Story:** As an operator, I want to run the crawler from the command line, so that I can trigger a crawl and configure it with flags.

#### Acceptance Criteria
1. THE `master` package SHALL expose a runnable entry point (`python -m master`) that runs the crawler.
2. THE entry point SHALL accept flags for the country list, page source mode and location, selection count, output base directory, and log level, reusing the Phase 1 shared CLI parser for shared options.
3. WHEN `--help` is passed, THEN THE entry point SHALL print usage for all supported flags and exit with status 0.
4. WHEN an unknown or invalid flag is passed, THEN THE entry point SHALL print an error and exit with a non-zero status.

### Requirement 9: Tests
**User Story:** As a developer, I want offline tests for the crawler, so that Phase 2's functional output is verifiable without network access.

#### Acceptance Criteria
1. THE repository SHALL include tests under `tests/` that parse a saved Semrush ranking page fixture and assert that ranked links are extracted in ascending rank order.
2. THE tests SHALL assert that top-N selection returns at most 20 links and fewer when the fixture yields fewer than the configured count.
3. THE tests SHALL assert that generated disk paths are deterministic for the same country, rank, and link.
4. THE tests SHALL assert that a page with no parseable ItemList is reported as a country failure rather than raising an unhandled exception.
5. THE tests SHALL run with `pytest` and SHALL NOT require network access.
