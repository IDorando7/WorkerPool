# Design Document

## Overview

Phase 6 polishes observability for WorkerPool without touching its download, queue, or message behavior. The system already works end to end and already logs through a shared `common/logging_setup.py`; the master already emits structured crawl and enqueue summaries. This phase adds, in order of weight:

1. A richer but backward-compatible **logging setup** in `common/logging_setup.py`: selectable human-readable vs JSON-lines format, optional file output under a configurable logs directory (with graceful fallback), and the existing timestamp/level/component contract preserved.
2. A small **worker run-counters** abstraction (`worker/stats.py`) that tallies downloaded / permanently-failed / malformed / recovered jobs, with the worker loop incrementing it and logging a single end-of-run summary — including after Ctrl+C.
3. **Config plumbing** in `common/config.py` (and the worker/master loaders) for the new `--log-format`, `--log-file`, and `--logs-dir` options, following the established CLI > env > default precedence.
4. An **optional periodic counter monitor** that logs the running counters at a configured interval, driven by the existing loop's `should_continue` cadence so it never blocks processing and needs no threads.

### Key decisions

- **Standard library only.** JSON-lines uses `json`; file output uses `logging.FileHandler`; directory creation uses `pathlib`/`os`. No new runtime dependency, consistent with the project's stdlib-first steering.
- **Extend, don't rewrite, `setup_logging`.** Its signature grows keyword-only, optional parameters with defaults that reproduce today's behavior, so every existing caller keeps working and Requirement 9 (no regression) holds.
- **Counters live in a dedicated module** (`worker/stats.py`) as a plain mutable dataclass with explicit `record_*` methods, so the counting invariant (each job in exactly one category) is enforced in one place and is cheap to property-test.
- **Summary emitted in a `finally`.** The worker's `main` wraps recovery + loop in `try/finally` so the summary is logged on normal exit, interrupt, or drained queue (Requirement 5.2).
- **Periodic monitor is pull-based, not threaded.** A small helper is invoked once per loop iteration and decides, from an injected clock, whether the interval elapsed. This keeps it offline-testable and guarantees it cannot block claiming (Requirement 8.3).

## Architecture

```mermaid
flowchart TD
    subgraph common
        CFG[common/config.py<br/>+ --log-format, --log-file, --logs-dir]
        LOG[common/logging_setup.py<br/>setup_logging: format + file + fallback]
    end
    subgraph worker
        WCFG[worker/config.py<br/>LogOptions + monitor-interval]
        STATS[worker/stats.py<br/>RunCounters]
        WMAIN[worker/__main__.py<br/>loop increments counters,<br/>periodic monitor, final summary]
    end
    subgraph master
        MMAIN[master/__main__.py<br/>crawl + enqueue summaries<br/>through shared setup]
    end

    CFG --> LOG
    CFG --> WCFG
    WCFG --> WMAIN
    LOG --> WMAIN
    LOG --> MMAIN
    STATS --> WMAIN
```

The only new module is `worker/stats.py`. `common/logging_setup.py` and `common/config.py` are extended in place; `worker/config.py`, `worker/__main__.py`, and `master/__main__.py` consume the extensions.

### Logging configuration flow

```mermaid
sequenceDiagram
    participant Main as process main()
    participant Cfg as config loader
    participant Setup as setup_logging
    participant Root as root logger

    Main->>Cfg: load config (level, format, file, logs_dir)
    Cfg-->>Main: resolved LogOptions
    Main->>Setup: setup_logging(component, options)
    Setup->>Setup: choose Formatter (plain | json-lines)
    Setup->>Root: attach console handler
    alt file logging enabled
        Setup->>Setup: mkdir logs_dir (parents, exist_ok)
        alt dir/file openable
            Setup->>Root: attach FileHandler(logs_dir/component.log)
        else open fails
            Setup->>Root: log warning to console; skip file handler
        end
    end
    Setup-->>Main: logger named for component
```

## Components and interfaces

### `common/logging_setup.py` (extended)

```python
LogFormat = Literal["plain", "json"]

def setup_logging(
    component: str,
    level: str = "INFO",
    *,
    log_format: LogFormat = "plain",
    log_file: bool = False,
    logs_dir: str = "logs",
) -> logging.Logger:
    """Configure the root logger and return a component logger.

    Backward compatible: called with only (component, level) it behaves exactly
    as Phase 1 — a single console StreamHandler with the plain
    '%(asctime)s %(levelname)s [component] %(message)s' format.

    log_format="json" installs a JsonLinesFormatter emitting one JSON object per
    record with keys: time, level, component, message.

    log_file=True additionally attaches a FileHandler at
    f"{logs_dir}/{component}.log", creating logs_dir if needed. Console output is
    always kept. If the directory cannot be created or the file cannot be opened,
    the failure is logged to the console and the process continues with console
    logging only.
    """
```

```python
class JsonLinesFormatter(logging.Formatter):
    """Render each LogRecord as a single-line JSON object.

    format(record) returns json.dumps({...}) with no embedded newlines, so one
    record maps to exactly one line. Keys: time (formatted asctime), level
    (levelname), component (the tag), message (record.getMessage()).
    """
```

- An unknown `level` falls back to `INFO` (unchanged from Phase 1), satisfying 1.4.
- The component tag is bound at setup time (closure/attribute) so plain and JSON formats both carry it without callers passing an `extra` dict — preserving every existing `log.info(...)` call site (1.1, 1.3).

### `common/config.py` (extended)

New module constants and shared flags on `build_arg_parser`:

| Flag | Env | Default | Meaning |
| --- | --- | --- | --- |
| `--log-format` | `LOG_FORMAT` | `plain` | `plain` or `json` (7.2, 2.3) |
| `--log-file` | `LOG_FILE` | `false` | enable file output (7.3) |
| `--logs-dir` | `LOGS_DIR` | `logs` | directory for log files (7.3) |

`Config` gains `log_format: str`, `log_file: bool`, `logs_dir: str`. `--log-format` uses `choices=["plain","json"]` so an invalid value makes `argparse` exit non-zero naming the option (7.5). `--log-file` is parsed as a bool-ish flag (`store_true` plus env coercion). Precedence stays CLI > env > default via the env-as-argparse-default pattern already in the file (7.4).

### `worker/config.py` (extended)

`WorkerConfig` gains the inherited `log_format` / `log_file` / `logs_dir` fields plus:

| Flag | Env | Default | Meaning |
| --- | --- | --- | --- |
| `--monitor-interval` | `MONITOR_INTERVAL` | `0.0` | seconds between periodic counter logs; `0` disables (8.1, 8.2) |

A helper `log_options(config) -> dict` packages the logging kwargs passed to `setup_logging`, keeping the call sites tidy.

### `worker/stats.py` (new)

```python
@dataclass
class RunCounters:
    """In-memory tallies for one worker run (Requirement 4)."""
    downloaded: int = 0
    permanently_failed: int = 0
    malformed: int = 0
    recovered: int = 0

    def record_downloaded(self) -> None: ...
    def record_permanently_failed(self) -> None: ...
    def record_malformed(self) -> None: ...
    def record_recovered(self) -> None:
        """Mark that the job just counted came from startup recovery.
        Orthogonal to the outcome counters; does not change the partition."""

    @property
    def processed(self) -> int:
        """downloaded + permanently_failed + malformed — the partition total."""

    def summary_fields(self) -> dict[str, int]:
        """The four counts, for the end-of-run summary log."""
```

The three outcome methods are the only ways to advance the partition; `record_recovered` is a side tally. This localizes the "exactly one category" invariant.

### `worker/__main__.py` (extended)

- `process_claimed` returns an outcome enum/flag (`SAVED`, `FAILED`, `MALFORMED`) instead of a bare bool, so `handle_claim` can advance exactly one counter.
- `handle_claim(client, payload, config, log, counters, *, recovered=False, http_get, sleep)` records the outcome, and when `recovered=True` also calls `record_recovered`.
- `recover_inprogress` passes `recovered=True`.
- `run_loop` takes the `counters` and an optional `monitor` callback invoked each iteration (after any claim) to emit periodic counter logs.
- `main` constructs one `RunCounters`, wires logging from the resolved options, and wraps recovery + loop in `try/finally` to log the summary (`log.info("Run summary: downloaded=%d permanently_failed=%d malformed=%d recovered=%d", ...)`) on every exit path including `KeyboardInterrupt`.

### `master/__main__.py` (extended)

Only the `setup_logging` call changes, to pass the resolved log format/file/dir. The crawl and enqueue summary lines (6.1–6.3) already exist and are preserved verbatim; they now render under the selected format.

### Periodic monitor

```python
def make_monitor(
    interval: float, counters: RunCounters, log: logging.Logger,
    *, now: Callable[[], float] = time.monotonic,
) -> Callable[[], None]:
    """Return a no-arg callback. If interval <= 0 it is a no-op (8.2).
    Otherwise each call checks the injected clock and, once `interval` seconds
    have passed since the last emission, logs the current counters (8.1).
    It performs only a comparison and a log call, so it cannot block the loop
    beyond a single log write (8.3)."""
```

Injecting `now` makes interval behavior deterministic in tests with no real sleeping.

## Data models

- **`RunCounters`** — four non-negative integers; `processed = downloaded + permanently_failed + malformed`; `recovered` is independent and satisfies `recovered <= processed`.
- **`LogFormat`** — `"plain" | "json"`.
- **JSON-lines record** — object with keys `time`, `level`, `component`, `message` (all strings); exactly one per output line.
- **Task message** — unchanged: `{"link": str, "disk_path": str}` (Requirement 9.1).

## Error handling

- **Unknown log level** → fall back to `INFO` (1.4); no raise.
- **Invalid `--log-format`** → `argparse` `choices` rejects it, exits status 2 naming the option (7.5).
- **Logs dir/file not creatable or openable** → catch `OSError`, log a warning to the console handler, continue with console-only logging (3.5). File-logging failure never aborts the run.
- **Redis connection invalid at startup** → unchanged Phase 5 behavior: log and exit non-zero before any job (9.4). The run summary is not expected in this path because no run began.
- **`KeyboardInterrupt`** → caught in `main`; the `finally` still logs the run summary (5.2), then exit 0.
- **Periodic monitor** → a logging error inside the monitor must not propagate into the loop; the monitor only reads counters and logs, and any handler error is swallowed by logging itself.

## Testing strategy

Property-based testing applies to the counting and JSON-lines behavior; everything else (file I/O side effects, CLI precedence, periodic timing, format selection, regressions) is covered by example, edge-case, integration, or smoke tests. The project uses **Hypothesis** (already a dev dependency from Phase 5) with at least **100 examples** per property, and **pytest** for the rest. All tests run offline: `fakeredis`, mocked HTTP, injected `sleep`/clock, and `tmp_path` for files.

- **Property tests** (`tests/test_worker_stats.py`, `tests/test_logging_setup.py`): the three correctness properties below, one test each.
- **Example / edge-case tests**: formatter field presence (1.1, 1.2), format selection and default (2.1, 2.3), file creation + naming + console-also + fallback (3.1–3.5), interrupt-still-summarizes and all-zero summary (5.2, 5.4), master summaries (6.1–6.3), each logging CLI/env option and precedence and invalid-value exit (7.1–7.5), periodic monitor on/off/non-blocking (8.1–8.3), connection fail-fast (9.4).
- **Smoke / regression**: the existing Phase 1–5 suites continue to pass unchanged (9.2, 9.3, 9.5), and the message-format tests cover 9.1.

Mapping: P1 → 4.1–4.6; P2 → 5.1, 5.3; P3 → 2.2, 2.4.

## Correctness Properties

### Property 1: Outcome counters partition the claimed jobs

For any finite sequence of claimed-job outcomes (each one of saved, permanently-failed, or malformed) applied to a fresh `RunCounters` via the corresponding `record_*` method, the sum `downloaded + permanently_failed + malformed` equals the number of outcomes applied, each individual counter equals the number of its own outcomes, and `recovered` equals the number of `record_recovered` calls and never exceeds `processed`.

**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.5, 4.6**

### Property 2: The run summary equals the final counter state

For any finite sequence of outcomes applied to a `RunCounters`, the fields reported by `summary_fields()` (and thus the values rendered in the end-of-run summary log) are exactly the final `downloaded`, `permanently_failed`, `malformed`, and `recovered` values — no count is dropped, duplicated, or altered between tallying and reporting.

**Validates: Requirements 5.1, 5.3**

### Property 3: JSON-lines output is a per-line parse round trip

For any finite sequence of log messages emitted at arbitrary levels through a logger configured with `log_format="json"`, splitting the captured output on newlines yields one JSON object per emitted record, and every such object parses successfully and contains the keys `time`, `level`, `component`, and `message`, with `message` equal to the logged message and `component` equal to the configured component tag.

**Validates: Requirements 2.2, 2.4**
