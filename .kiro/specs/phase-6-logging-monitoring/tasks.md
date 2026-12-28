# Implementation Plan — Phase 6: Logging, Monitoring & System Polishing

## Overview

These tasks implement the observability polish described in `design.md` without changing the crawl,
enqueue, download, retry, recovery, queue, or message behavior of Phases 1–5. The work is additive
and backward compatible: `common/logging_setup.py` and `common/config.py` grow optional
parameters/flags that default to today's behavior, one new module `worker/stats.py` holds the run
counters, and the worker/master mains consume the extensions.

Build order: extend the logging setup (format + file output + fallback) and the run-counters module
first (independent of each other), each with its tests; then the shared and worker config flags;
then wire the worker loop (counters, periodic monitor, end-of-run summary) and the master logging
call; then the regression/verification pass.

All tests run offline: `fakeredis` for Redis, `unittest.mock` for HTTP, injected `sleep`/clock so no
real delay occurs, and `tmp_path` for file output. Property tests use **Hypothesis** (already a dev
dependency) with at least 100 examples each, mapped one-to-one to the design's correctness
properties.

## Tasks

- [x] 1. Extend `common/logging_setup.py` with format, file output, and fallback
  - Add a `JsonLinesFormatter(logging.Formatter)` whose `format(record)` returns a single-line `json.dumps({...})` with keys `time`, `level`, `component`, `message` (no embedded newlines).
  - Extend `setup_logging(component, level="INFO", *, log_format="plain", log_file=False, logs_dir="logs")`: keep the existing plain console format when called as before; install the JSON-lines formatter when `log_format="json"`; bind the component tag at setup time so existing `log.info(...)` call sites need no `extra` dict.
  - When `log_file=True`, create `logs_dir` (parents, `exist_ok`) and attach a `FileHandler` at `f"{logs_dir}/{component}.log"` in addition to the console handler.
  - Keep the unknown-level fallback to `INFO`.
  - _Requirements: 1.1, 1.2, 1.3, 1.4, 2.1, 2.2, 2.3, 2.4, 3.1, 3.2, 3.3, 3.4_

- [x] 2. Add file-logging fallback on OS errors in `common/logging_setup.py`
  - Wrap directory creation and `FileHandler` construction in a `try/except OSError`; on failure log a warning through the console handler and continue with console-only logging (no raise).
  - _Requirements: 3.5_

- [x] 3. Write logging-setup tests in `tests/test_logging_setup.py`
  - [x] 3.1 Property: JSON-lines output is a per-line parse round trip (maps to design Property 3)
    - With Hypothesis over sequences of messages at arbitrary levels emitted through a `log_format="json"` logger, assert splitting the captured stream on newlines yields one JSON object per record, each parsing successfully with keys `time`/`level`/`component`/`message`, `message` equal to the logged text and `component` equal to the configured tag.
    - Capture output via an in-memory stream handler; >= 100 examples.
    - _Requirements: 2.2, 2.4_
  - [x] 3.2 Example: plain default, format selection, and field presence
    - Called as `setup_logging(component, level)` output is the plain format and carries timestamp, level, and the component tag; `log_format="json"` switches to JSON-lines; one consistent format within a run.
    - _Requirements: 1.1, 1.2, 2.1, 2.3_
  - [x] 3.3 Example: file output creation, naming, console-also, and fallback
    - With `log_file=True` and a `tmp_path` `logs_dir`: the directory is created if missing, records are written to `{component}.log`, master and worker tags yield distinct file names, and the console still receives records.
    - Simulate an unwritable `logs_dir`/`open` failure (e.g. monkeypatch) and assert a console warning is logged and the run continues with console-only logging.
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5_
  - [x] 3.4 Edge case: unknown log level falls back to INFO
    - An unrecognized level name configures the logger at `INFO` rather than raising.
    - _Requirements: 1.4_

- [x] 4. Implement `worker/stats.py` run counters
  - Define `RunCounters` (mutable dataclass) with `downloaded`, `permanently_failed`, `malformed`, `recovered` ints defaulting to 0.
  - Add `record_downloaded`, `record_permanently_failed`, `record_malformed` (each advances exactly one outcome counter) and `record_recovered` (orthogonal side tally).
  - Add `processed` property (`downloaded + permanently_failed + malformed`) and `summary_fields() -> dict[str, int]` returning the four counts.
  - PEP 8, type hints, docstrings; import nothing from `master` or Redis.
  - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6_

- [x] 5. Write run-counter property tests in `tests/test_worker_stats.py`
  - [x] 5.1 Property: outcome counters partition the claimed jobs (maps to design Property 1)
    - With Hypothesis over sequences of outcomes applied to a fresh `RunCounters`, assert `processed == len(sequence)`, each counter equals the count of its own outcome, `recovered` equals the number of `record_recovered` calls, and `recovered <= processed`.
    - >= 100 examples.
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6_
  - [x] 5.2 Property: summary equals final counter state (maps to design Property 2)
    - With Hypothesis over outcome sequences, assert `summary_fields()` equals the final `downloaded`/`permanently_failed`/`malformed`/`recovered` values exactly.
    - >= 100 examples.
    - _Requirements: 5.1, 5.3_

- [x] 6. Add shared logging flags to `common/config.py`
  - Extend `Config` with `log_format: str`, `log_file: bool`, `logs_dir: str` and add to `build_arg_parser`: `--log-format` (`choices=["plain","json"]`, env `LOG_FORMAT`, default `plain`), `--log-file` (bool-ish, env `LOG_FILE`, default false), `--logs-dir` (env `LOGS_DIR`, default `logs`).
  - Keep precedence CLI > env > default via the env-as-argparse-default pattern; populate the new fields in `load_config`.
  - `--log-format` `choices` makes an invalid value exit non-zero naming the option.
  - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 2.3_

- [x] 7. Extend `worker/config.py` with the logging fields and monitor interval
  - Thread the inherited `log_format`/`log_file`/`logs_dir` into `WorkerConfig` from the shared parser.
  - Add `--monitor-interval` (`MONITOR_INTERVAL` env, default `0.0`; `0` disables periodic monitoring) and a `monitor_interval: float` field.
  - Add `log_options(config) -> dict` packaging the `setup_logging` keyword arguments.
  - Keep the shared and Phase 4/5 flags unchanged.
  - _Requirements: 7.1, 7.2, 7.3, 7.4, 8.1, 8.2_

- [x] 8. Write config tests in `tests/test_logging_config.py`
  - Assert defaults, env defaults, and CLI-beats-env precedence for `--log-format`, `--log-file`, `--logs-dir`, and `--monitor-interval`.
  - Assert an invalid `--log-format` value exits non-zero and the message names the option.
  - Assert `log_options(config)` carries the resolved format/file/dir.
  - Offline; use `monkeypatch` for env and `pytest.raises(SystemExit)` for the invalid case.
  - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 8.2_

- [x] 9. Add the periodic monitor helper in `worker/__main__.py`
  - Implement `make_monitor(interval, counters, log, *, now=time.monotonic) -> Callable[[], None]`: a no-op when `interval <= 0`; otherwise each call compares the injected clock against the last emission and, once `interval` elapsed, logs the current counters and updates the last-emission time.
  - The callback only reads counters and logs, so it cannot block the loop.
  - _Requirements: 8.1, 8.2, 8.3_

- [x] 10. Wire counters, monitor, and end-of-run summary into `worker/__main__.py`
  - Change `process_claimed` to return an outcome (`SAVED`/`FAILED`/`MALFORMED`) instead of a bare bool.
  - Update `handle_claim(..., counters, *, recovered=False, http_get, sleep)` to record exactly one outcome counter and, when `recovered=True`, also `record_recovered`.
  - Make `recover_inprogress` pass `recovered=True`; have `run_loop` accept `counters` and an optional `monitor` callback invoked once per iteration.
  - In `main`, build one `RunCounters`, call `setup_logging` with the resolved `log_options`, build the monitor from `monitor_interval`, and wrap recovery + loop in `try/finally` so a single `Run summary: downloaded=… permanently_failed=… malformed=… recovered=…` line is logged on normal exit, drained queue, and `KeyboardInterrupt`.
  - Preserve the Phase 5 fail-fast connection check before any claim and all existing download/retry/recovery behavior.
  - _Requirements: 4.2, 4.3, 4.4, 4.5, 5.1, 5.2, 5.3, 5.4, 8.1, 8.3, 9.2, 9.3, 9.4_

- [x] 11. Update `master/__main__.py` logging call
  - Pass the resolved `log_format`/`log_file`/`logs_dir` into `setup_logging`; leave the crawl and enqueue summary lines unchanged so they render under the selected format.
  - _Requirements: 1.3, 6.1, 6.2, 6.3_

- [x] 12. Write worker loop and summary tests in `tests/test_worker_summary.py`
  - [x] 12.1 Example: end-of-run summary on normal exit and all-zero when idle
    - Drive a bounded `run_loop` over a mix of saved/failed/malformed jobs on `fakeredis`; assert the final summary line reports counts matching the processed jobs; a run that claims nothing logs an all-zero summary.
    - _Requirements: 5.1, 5.3, 5.4_
  - [x] 12.2 Example: summary still logged after interrupt
    - Inject a `should_continue`/loop body that raises `KeyboardInterrupt` after some jobs; assert `main` logs the summary reflecting jobs processed before the interrupt and returns 0.
    - _Requirements: 5.2_
  - [x] 12.3 Example: recovered jobs increment both recovered and their outcome
    - Preload the in-progress list; after `recover_inprogress` the recovered counter equals the recovered jobs and each is also counted under its outcome.
    - _Requirements: 4.5_
  - [x] 12.4 Example: periodic monitor on, off, and non-blocking
    - With `monitor_interval > 0` and an injected clock, periodic counter lines are emitted at the interval; with `monitor_interval = 0` none are emitted but the end summary still is; processing count is unaffected by the monitor.
    - _Requirements: 8.1, 8.2, 8.3_

- [x] 13. Verify Phase 6 output and regression
  - Run `pytest` and confirm all Phase 1–6 tests pass offline (no live Redis, no network, no real delay).
  - Confirm `python -m worker --help` and `python -m master --help` list `--log-format`, `--log-file`, `--logs-dir` (and worker `--monitor-interval`) and exit 0; an invalid `--log-format` exits non-zero.
  - Confirm a `json` run emits one JSON object per line and a `--log-file` run writes `logs/{component}.log` while still printing to the console.
  - Confirm the Phase 5 fail-fast connection behavior and the existing message/queue/retry behavior are unchanged.
  - _Requirements: 2.4, 3.1, 3.4, 7.5, 9.1, 9.2, 9.3, 9.4, 9.5_

- [~] 14. Optional: live JSON-lines + file-logging demo
  - With a local Redis, run the master and a worker with `--log-format json --log-file`, enqueue a small batch, and confirm both `logs/master.log` and `logs/worker.log` contain parseable JSON-lines and the worker logs a final run summary.
  - _Requirements: 2.2, 3.1, 3.3, 5.1_

## Notes

- Tasks are additive and backward compatible: `setup_logging` and `build_arg_parser` keep their
  current behavior when the new options are not set, so Phases 1–5 and their tests are unaffected.
- The only new module is `worker/stats.py`; everything else extends existing files.
- Property tasks (3.1, 5.1, 5.2) map one-to-one to design Properties 3, 1, and 2 and use Hypothesis
  with at least 100 examples.
- Task 14 is optional and needs a live Redis; all other tasks run fully offline.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1", "4"] },
    { "id": 1, "tasks": ["2", "5.1", "5.2", "6"] },
    { "id": 2, "tasks": ["3.1", "3.2", "3.3", "3.4", "7"] },
    { "id": 3, "tasks": ["8", "9"] },
    { "id": 4, "tasks": ["10", "11"] },
    { "id": 5, "tasks": ["12.1", "12.2", "12.3", "12.4"] },
    { "id": 6, "tasks": ["13"] },
    { "id": 7, "tasks": ["14"] }
  ]
}
```
