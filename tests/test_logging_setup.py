"""Tests for the logging setup (common/logging_setup.py).

Task 3.1 (this module, Property 3 from ``design.md``): for any finite sequence
of log messages emitted at arbitrary levels through a logger configured with
``log_format="json"``, splitting the captured output on newlines yields one
JSON object per record, and every object parses successfully with keys
``time``/``level``/``component``/``message``, ``message`` equal to the logged
text and ``component`` equal to the configured tag.

Output is captured through an in-memory stream handler that carries the real
``JsonLinesFormatter`` installed by :func:`common.logging_setup.setup_logging`,
so the production formatting path is exercised. Fully offline: no Redis, no
network, no delay.

Validates: Requirements 2.2, 2.4
"""

from __future__ import annotations

import io
import json
import logging

from hypothesis import given, settings
from hypothesis import strategies as st

from common.logging_setup import setup_logging

# Standard logging levels a record can be emitted at. The logger is configured
# at DEBUG below so every one of these passes the level threshold and reaches
# the captured stream.
_LEVELS = (
    logging.DEBUG,
    logging.INFO,
    logging.WARNING,
    logging.ERROR,
    logging.CRITICAL,
)

# JSON-lines maps one record to one line, so the invariant is stated in terms
# of splitting on newlines. Exclude newline and carriage-return characters from
# generated messages so a single logged message cannot span multiple lines.
_message_text = st.text(
    alphabet=st.characters(blacklist_characters="\n\r"),
    max_size=80,
)

# A (level, message) pair; the level is arbitrary across the standard set.
_log_records = st.lists(
    st.tuples(st.sampled_from(_LEVELS), _message_text),
    max_size=30,
)


def _capture_json_lines_stream(component: str) -> io.StringIO:
    """Configure a JSON-lines logger for ``component`` and capture its output.

    Calls the real :func:`setup_logging` with ``log_format="json"`` (which sets
    ``root.handlers`` to a single console handler carrying ``JsonLinesFormatter``),
    then redirects that handler's stream to an in-memory :class:`io.StringIO` so
    every emitted record is captured exactly as the production formatter renders
    it. The root level is lowered to ``DEBUG`` so records at any standard level
    are emitted.
    """
    setup_logging(component, level="DEBUG", log_format="json")
    stream = io.StringIO()
    root = logging.getLogger()
    # setup_logging installs exactly one StreamHandler as root.handlers[0];
    # point it at the in-memory buffer, keeping its JsonLinesFormatter.
    handler = root.handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)
    return stream


@settings(max_examples=150, deadline=None)
@given(
    component=st.sampled_from(["master", "worker"]),
    records=_log_records,
)
def test_json_lines_output_is_per_line_parse_round_trip(component, records):
    """Property 3: JSON-lines output is a per-line parse round trip.

    Validates: Requirements 2.2, 2.4
    """
    stream = _capture_json_lines_stream(component)
    log = logging.getLogger(component)

    for level, message in records:
        log.log(level, message)

    captured = stream.getvalue()
    # A trailing newline (one per record) leaves an empty final field after the
    # split; drop it so the lines correspond one-to-one with emitted records.
    lines = captured.split("\n")
    assert lines and lines[-1] == ""
    lines = lines[:-1]

    # One JSON object per emitted record.
    assert len(lines) == len(records)

    for line, (level, message) in zip(lines, records):
        payload = json.loads(line)
        assert set(payload) == {"time", "level", "component", "message"}
        assert payload["message"] == message
        assert payload["component"] == component
        assert payload["level"] == logging.getLevelName(level)

# ---------------------------------------------------------------------------
# Task 3.2 — Example tests: plain default, format selection, field presence.
#
# These cover the human-readable default path (plain format carrying a
# timestamp, a level, and the component tag), the JSON-lines format selection,
# and the "one consistent format within a run" guarantee. They are independent
# of the Task 3.1 property test above and use their own helper/constant names.
#
# Validates: Requirements 1.1, 1.2, 2.1, 2.3
# ---------------------------------------------------------------------------

import re

# A plain-format record rendered by the default formatter looks like
# "<asctime> <LEVEL> [<component>] <message>". The asctime default is
# "YYYY-MM-DD HH:MM:SS,mmm"; match its shape loosely so the test asserts a
# timestamp is present without pinning the exact clock value.
_PLAIN_LINE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} "  # timestamp
    r"(DEBUG|INFO|WARNING|ERROR|CRITICAL) "         # level name
    r"\[(?P<component>[^\]]+)\] "                    # [component] tag
    r"(?P<message>.*)$"                              # message
)


def _capture_handler_stream(component: str, **setup_kwargs) -> io.StringIO:
    """Configure logging for ``component`` and capture its single handler's output.

    Calls the real :func:`setup_logging` with the given keyword arguments,
    then redirects the installed console handler's stream to an in-memory
    :class:`io.StringIO`, keeping whatever formatter ``setup_logging`` chose.
    The root level is lowered to ``DEBUG`` so records at any level are emitted.
    """
    setup_logging(component, level="DEBUG", **setup_kwargs)
    stream = io.StringIO()
    root = logging.getLogger()
    handler = root.handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)
    return stream


def test_default_call_uses_plain_format_with_timestamp_level_component():
    """Default ``setup_logging(component, level)`` emits the plain format.

    Each record carries a timestamp, its level name, and the component tag, and
    the message text is preserved.

    Validates: Requirements 1.1, 2.3
    """
    stream = _capture_handler_stream("master")  # no log_format -> plain default
    logging.getLogger("master").warning("hello world")

    line = stream.getvalue().rstrip("\n")
    match = _PLAIN_LINE_RE.match(line)
    assert match is not None, f"plain line did not match expected shape: {line!r}"
    assert match.group("component") == "master"
    assert match.group("message") == "hello world"
    assert "WARNING" in line


def test_json_format_selection_emits_single_line_json_object():
    """``log_format='json'`` switches output to a single-line JSON object.

    The object carries the timestamp, level, component tag, and message.

    Validates: Requirements 2.1
    """
    stream = _capture_handler_stream("worker", log_format="json")
    logging.getLogger("worker").error("boom")

    line = stream.getvalue().rstrip("\n")
    assert "\n" not in line  # exactly one line for one record
    payload = json.loads(line)
    assert set(payload) == {"time", "level", "component", "message"}
    assert payload["level"] == "ERROR"
    assert payload["component"] == "worker"
    assert payload["message"] == "boom"


def test_format_is_consistent_within_a_run_plain():
    """Within one plain-format run every record matches the plain shape.

    No record switches format mid-run.

    Validates: Requirements 1.2
    """
    stream = _capture_handler_stream("worker")  # plain default
    log = logging.getLogger("worker")
    log.info("first")
    log.warning("second")
    log.error("third")

    lines = [ln for ln in stream.getvalue().split("\n") if ln]
    assert len(lines) == 3
    for line in lines:
        assert _PLAIN_LINE_RE.match(line) is not None, line
        # Not JSON: a plain line is not a parseable JSON object.
        try:
            json.loads(line)
        except json.JSONDecodeError:
            pass
        else:  # pragma: no cover - would indicate a format mix-up
            raise AssertionError(f"plain run produced a JSON line: {line!r}")


def test_format_is_consistent_within_a_run_json():
    """Within one JSON-lines run every record parses as a JSON object.

    No record falls back to the plain shape.

    Validates: Requirements 1.2, 2.1
    """
    stream = _capture_handler_stream("master", log_format="json")
    log = logging.getLogger("master")
    log.info("first")
    log.warning("second")
    log.error("third")

    lines = [ln for ln in stream.getvalue().split("\n") if ln]
    assert len(lines) == 3
    for line in lines:
        payload = json.loads(line)  # raises if any line is not JSON
        assert set(payload) == {"time", "level", "component", "message"}
        assert payload["component"] == "master"
# ---------------------------------------------------------------------------
# Task 3.3 — Example tests: file output creation, naming, console-also, fallback.
#
# These cover the optional file-logging path: enabling it creates the logs
# directory, writes records to a per-component file, and keeps emitting to the
# console; a per-component file name keeps master and worker output separate;
# and an OSError while preparing the file (directory or open failure) degrades
# to console-only logging with a warning rather than raising. They are
# independent of the Task 3.1/3.2 tests above and use their own
# helper/constant names.
#
# Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5
# ---------------------------------------------------------------------------

from pathlib import Path


def _redirect_console_to_buffer() -> io.StringIO:
    """Point the installed console handler at an in-memory buffer.

    :func:`setup_logging` installs the console handler as ``root.handlers[0]``
    (a :class:`logging.StreamHandler` that is *not* a file handler). Redirect
    its stream to a fresh :class:`io.StringIO` so console output can be
    inspected without touching stderr, keeping whatever formatter was chosen.
    Returns the buffer the console now writes to.
    """
    root = logging.getLogger()
    console = root.handlers[0]
    assert isinstance(console, logging.StreamHandler)
    assert not isinstance(console, logging.FileHandler)
    buffer = io.StringIO()
    console.setStream(buffer)
    return buffer


def _close_file_handlers() -> None:
    """Close and detach any file handlers on the root logger.

    Keeps a test from leaving an open file handle on the per-test ``tmp_path``
    directory after it has made its assertions.
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, logging.FileHandler):
            handler.close()
            root.removeHandler(handler)


def test_file_logging_creates_dir_writes_file_and_also_logs_to_console(tmp_path):
    """``log_file=True`` creates the logs dir, writes the file, and keeps console.

    The ``logs_dir`` is created when missing, records land in
    ``{component}.log`` under it, and the same records still reach the console
    stream.

    Validates: Requirements 3.1, 3.2, 3.4
    """
    logs_dir = tmp_path / "logs_created_on_demand"
    assert not logs_dir.exists()  # directory must be created by setup_logging

    logger = setup_logging(
        "master",
        level="DEBUG",
        log_file=True,
        logs_dir=str(logs_dir),
    )
    console = _redirect_console_to_buffer()

    logger.info("persisted line")

    # Flush the file handler so its buffer reaches disk before reading.
    for handler in logging.getLogger().handlers:
        handler.flush()

    assert logs_dir.is_dir()  # 3.2: directory created if missing

    log_path = logs_dir / "master.log"
    assert log_path.is_file()  # 3.1/3.3: records written to {component}.log
    file_contents = log_path.read_text(encoding="utf-8")
    assert "persisted line" in file_contents

    # 3.4: the console stream also received the record.
    assert "persisted line" in console.getvalue()

    _close_file_handlers()


def test_master_and_worker_tags_yield_distinct_file_names(tmp_path):
    """Per-component file names keep master and worker output separate.

    Validates: Requirements 3.3
    """
    logs_dir = tmp_path / "per_component_files"

    master_log = setup_logging(
        "master", level="DEBUG", log_file=True, logs_dir=str(logs_dir)
    )
    master_log.info("from the master")
    _close_file_handlers()

    worker_log = setup_logging(
        "worker", level="DEBUG", log_file=True, logs_dir=str(logs_dir)
    )
    worker_log.info("from the worker")
    for handler in logging.getLogger().handlers:
        handler.flush()

    master_path = logs_dir / "master.log"
    worker_path = logs_dir / "worker.log"
    assert master_path.is_file()
    assert worker_path.is_file()
    assert master_path != worker_path  # distinct file names per component

    assert "from the master" in master_path.read_text(encoding="utf-8")
    assert "from the worker" in worker_path.read_text(encoding="utf-8")

    _close_file_handlers()


def test_file_logging_falls_back_to_console_on_mkdir_oserror(tmp_path, monkeypatch):
    """An ``OSError`` creating the logs dir degrades to console-only logging.

    A warning naming the failure reaches the console, no exception propagates,
    and ordinary logging keeps working through the console handler.

    Validates: Requirements 3.5
    """
    # The console handler is built as StreamHandler() with no explicit stream,
    # so it binds to sys.stderr at construction time. Redirect stderr to an
    # in-memory buffer first so the fallback warning emitted *inside*
    # setup_logging is captured.
    buffer = io.StringIO()
    monkeypatch.setattr("sys.stderr", buffer)

    def _raise_mkdir(self, *args, **kwargs):
        raise OSError("mkdir refused by test")

    monkeypatch.setattr(Path, "mkdir", _raise_mkdir)

    logs_dir = tmp_path / "unwritable"
    # Must not raise despite mkdir failing.
    logger = setup_logging(
        "worker",
        level="DEBUG",
        log_file=True,
        logs_dir=str(logs_dir),
    )

    # No file handler should have been attached.
    root = logging.getLogger()
    assert not any(isinstance(h, logging.FileHandler) for h in root.handlers)

    # The fallback warning reached the console during setup.
    setup_output = buffer.getvalue()
    assert "File logging disabled" in setup_output

    # Console logging still works for subsequent records.
    logger.warning("still logging after fallback")
    assert "still logging after fallback" in buffer.getvalue()

    # The directory was never created because mkdir failed.
    assert not logs_dir.exists()


def test_file_logging_falls_back_to_console_on_open_oserror(tmp_path, monkeypatch):
    """An ``OSError`` opening the log file degrades to console-only logging.

    When the :class:`logging.FileHandler` cannot open its file the run
    continues with a console warning and no file handler attached.

    Validates: Requirements 3.5
    """
    buffer = io.StringIO()
    monkeypatch.setattr("sys.stderr", buffer)

    def _raise_open(self, *args, **kwargs):
        raise OSError("open refused by test")

    monkeypatch.setattr(logging.FileHandler, "__init__", _raise_open)

    logs_dir = tmp_path / "dir_exists_open_fails"
    logger = setup_logging(
        "master",
        level="DEBUG",
        log_file=True,
        logs_dir=str(logs_dir),
    )

    root = logging.getLogger()
    assert not any(isinstance(h, logging.FileHandler) for h in root.handlers)

    # The fallback warning reached the console during setup.
    assert "File logging disabled" in buffer.getvalue()

    # Console logging still works for subsequent records.
    logger.warning("console path survives open failure")
    assert "console path survives open failure" in buffer.getvalue()


# ---------------------------------------------------------------------------
# Task 3.4 — Edge case: unknown log level falls back to INFO.
#
# An unrecognized level name must configure the logger at INFO rather than
# raising. setup_logging resolves the level via logging.getLevelName and, when
# that does not yield an int, uses logging.INFO. This test exercises that
# fallback end to end through the public entry point. It is independent of the
# Task 3.1/3.2/3.3 tests above and uses its own constant name.
#
# Validates: Requirements 1.4
# ---------------------------------------------------------------------------

_UNRECOGNIZED_LEVEL_NAME = "BOGUS"


def test_unknown_log_level_falls_back_to_info_without_raising():
    """An unrecognized level name configures the logger at INFO, not an error.

    Calling :func:`setup_logging` with a level string that is not a known
    logging level must not raise, and the resulting logger's effective level
    must be ``INFO``.

    Validates: Requirements 1.4
    """
    logger = setup_logging("master", level=_UNRECOGNIZED_LEVEL_NAME)

    assert logger.getEffectiveLevel() == logging.INFO
    assert logging.getLogger().level == logging.INFO
