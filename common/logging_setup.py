"""Logging configuration for the WorkerPool job queue.

Uses only the standard-library :mod:`logging` module — no third-party
dependency. Each record carries a timestamp, level, and a component tag
(``"master"`` or ``"worker"``) so master and worker output is easy to tell
apart in a shared log stream.

Two output formats are supported, selectable per run:

- ``"plain"`` (default): the human-readable
  ``'%(asctime)s %(levelname)s [component] %(message)s'`` format.
- ``"json"``: a JSON-lines format where each record is a single-line JSON
  object with keys ``time``, ``level``, ``component``, and ``message``.

Logs always go to the console; with ``log_file=True`` they are additionally
written to ``f"{logs_dir}/{component}.log"``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Literal

LogFormat = Literal["plain", "json"]


class JsonLinesFormatter(logging.Formatter):
    """Render each :class:`logging.LogRecord` as a single-line JSON object.

    Each formatted record is a JSON object with the keys ``time`` (the
    formatted timestamp), ``level`` (the level name), ``component`` (the
    process tag bound at setup time), and ``message`` (the rendered log
    message). The output contains no embedded newlines, so one record maps to
    exactly one line on the log stream.
    """

    def __init__(self, component: str) -> None:
        """Create a formatter tagging every record with ``component``."""
        super().__init__()
        self.component = component

    def format(self, record: logging.LogRecord) -> str:
        """Return ``record`` as a single-line JSON object."""
        payload = {
            "time": self.formatTime(record),
            "level": record.levelname,
            "component": self.component,
            "message": record.getMessage(),
        }
        return json.dumps(payload)


def setup_logging(
    component: str,
    level: str = "INFO",
    *,
    log_format: LogFormat = "plain",
    log_file: bool = False,
    logs_dir: str = "logs",
) -> logging.Logger:
    """Configure the root logger and return a logger named for ``component``.

    Called as ``setup_logging(component, level)`` this behaves exactly as
    before: a single console handler using the plain format
    ``'%(asctime)s %(levelname)s [component] %(message)s'`` with ``component``
    substituted for the given tag, so every record includes a timestamp, its
    level, and the component identifier.

    ``level`` is a standard logging level name (e.g. ``"INFO"``, ``"DEBUG"``);
    an unknown value falls back to ``INFO``.

    ``log_format="json"`` installs :class:`JsonLinesFormatter`, emitting one
    JSON object per record with keys ``time``, ``level``, ``component``, and
    ``message``.

    When ``log_file`` is ``True`` the ``logs_dir`` directory is created if
    needed (including parents) and a :class:`logging.FileHandler` is attached
    at ``f"{logs_dir}/{component}.log"`` in addition to the console handler, so
    records go to both the file and the console. If the directory cannot be
    created or the file cannot be opened (:class:`OSError`), the failure is
    reported with a warning through the console handler and the run continues
    with console-only logging rather than raising.

    The component tag is bound into the formatter at setup time, so existing
    ``log.info(...)`` call sites need no ``extra`` dict.
    """
    numeric_level = logging.getLevelName(level.upper())
    if not isinstance(numeric_level, int):
        numeric_level = logging.INFO

    if log_format == "json":
        formatter: logging.Formatter = JsonLinesFormatter(component)
    else:
        # Embed the component directly in the format so records emitted through
        # plain logging calls (without an 'extra' dict) still carry the tag.
        fmt = f"%(asctime)s %(levelname)s [{component}] %(message)s"
        formatter = logging.Formatter(fmt)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    handlers: list[logging.Handler] = [console_handler]

    file_error: OSError | None = None
    if log_file:
        try:
            logs_path = Path(logs_dir)
            logs_path.mkdir(parents=True, exist_ok=True)
            file_handler = logging.FileHandler(logs_path / f"{component}.log")
            file_handler.setFormatter(formatter)
            handlers.append(file_handler)
        except OSError as exc:
            # The logs directory could not be created or the log file could
            # not be opened. Keep running with console-only logging and report
            # the failure through the console handler below (no re-raise).
            file_error = exc

    root = logging.getLogger()
    root.setLevel(numeric_level)
    # Replace existing handlers so repeated calls don't duplicate output.
    root.handlers = handlers

    logger = logging.getLogger(component)
    if file_error is not None:
        logger.warning(
            "File logging disabled: could not open log file in %r (%s); "
            "continuing with console-only logging.",
            logs_dir,
            file_error,
        )

    return logger
