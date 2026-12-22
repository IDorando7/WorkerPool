"""Logging configuration for the WorkerPool job queue.

Uses only the standard-library :mod:`logging` module — no third-party
dependency. Each record carries a timestamp, level, and a component tag
(``"master"`` or ``"worker"``) so master and worker output is easy to tell
apart in a shared log stream.
"""

from __future__ import annotations

import logging


def setup_logging(component: str, level: str = "INFO") -> logging.Logger:
    """Configure the root logger and return a logger named for ``component``.

    The root logger is configured with the format
    ``'%(asctime)s %(levelname)s [component] %(message)s'`` with ``component``
    substituted for the given tag, so every record includes a timestamp, its
    level, and the component identifier. ``level`` is a standard logging level
    name (e.g. ``"INFO"``, ``"DEBUG"``); an unknown value falls back to
    ``INFO``.
    """
    numeric_level = logging.getLevelName(level.upper())
    if not isinstance(numeric_level, int):
        numeric_level = logging.INFO

    # Embed the component directly in the format so records emitted through
    # plain logging calls (without an 'extra' dict) still carry the tag.
    fmt = f"%(asctime)s %(levelname)s [{component}] %(message)s"
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(fmt))

    root = logging.getLogger()
    root.setLevel(numeric_level)
    # Replace existing handlers so repeated calls don't duplicate output.
    root.handlers = [handler]

    return logging.getLogger(component)
