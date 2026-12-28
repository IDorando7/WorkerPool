"""Configuration for the WorkerPool job queue.

Resolves settings with precedence **CLI flag > environment variable > default**.
Environment-variable values are injected as ``argparse`` defaults so that this
precedence falls out of ``argparse`` naturally: an explicit flag overrides the
env-derived default, which in turn overrides the documented built-in default.
"""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass

DEFAULT_REDIS_HOST = "localhost"
DEFAULT_REDIS_PORT = 6379
DEFAULT_QUEUE_NAME = "workerpool:jobs"
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_DEQUEUE_TIMEOUT = 5
DEFAULT_LOG_FORMAT = "plain"
LOG_FORMAT_CHOICES = ("plain", "json")
DEFAULT_LOG_FILE = False
DEFAULT_LOGS_DIR = "logs"

_TRUE_ENV_VALUES = frozenset({"1", "true", "yes", "on"})


def _env_flag(name: str, default: bool) -> bool:
    """Coerce a bool-ish environment variable into a real ``bool``.

    When ``name`` is unset the built-in ``default`` is returned. Otherwise the
    value is read case-insensitively: ``1``/``true``/``yes``/``on`` enable the
    flag and anything else disables it. Used to supply the ``argparse`` default
    for a ``store_true`` flag so the env var can turn the flag on.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE_ENV_VALUES


@dataclass(frozen=True)
class Config:
    """Resolved configuration for a master or worker process."""

    redis_host: str = DEFAULT_REDIS_HOST
    redis_port: int = DEFAULT_REDIS_PORT
    queue_name: str = DEFAULT_QUEUE_NAME
    log_level: str = DEFAULT_LOG_LEVEL
    dequeue_timeout: int = DEFAULT_DEQUEUE_TIMEOUT
    log_format: str = DEFAULT_LOG_FORMAT
    log_file: bool = DEFAULT_LOG_FILE
    logs_dir: str = DEFAULT_LOGS_DIR


def build_arg_parser(description: str) -> argparse.ArgumentParser:
    """Build the shared CLI parser.

    Environment variables supply the default for each flag; when a variable is
    unset, the documented built-in default is used instead. The resulting
    defaults are what ``argparse`` applies when a flag is not passed, giving the
    precedence CLI flag > env var > default.
    """
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--redis-host",
        default=os.environ.get("REDIS_HOST", DEFAULT_REDIS_HOST),
        help="Redis server hostname (env REDIS_HOST, default %(default)r).",
    )
    parser.add_argument(
        "--redis-port",
        type=int,
        default=int(os.environ.get("REDIS_PORT", DEFAULT_REDIS_PORT)),
        help="Redis server port (env REDIS_PORT, default %(default)r).",
    )
    parser.add_argument(
        "--queue-name",
        default=os.environ.get("REDIS_QUEUE", DEFAULT_QUEUE_NAME),
        help="Redis list used as the job queue (env REDIS_QUEUE, default %(default)r).",
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("LOG_LEVEL", DEFAULT_LOG_LEVEL),
        help="Logging level (env LOG_LEVEL, default %(default)r).",
    )
    parser.add_argument(
        "--dequeue-timeout",
        type=int,
        default=DEFAULT_DEQUEUE_TIMEOUT,
        help="Seconds BRPOP blocks on an empty queue (default %(default)r).",
    )
    parser.add_argument(
        "--log-format",
        choices=LOG_FORMAT_CHOICES,
        default=os.environ.get("LOG_FORMAT", DEFAULT_LOG_FORMAT),
        help="Log output format (env LOG_FORMAT, default %(default)r).",
    )
    parser.add_argument(
        "--log-file",
        action="store_true",
        default=_env_flag("LOG_FILE", DEFAULT_LOG_FILE),
        help="Also write logs to a per-component file under --logs-dir "
        "(env LOG_FILE, default %(default)r).",
    )
    parser.add_argument(
        "--logs-dir",
        default=os.environ.get("LOGS_DIR", DEFAULT_LOGS_DIR),
        help="Directory for per-component log files (env LOGS_DIR, default %(default)r).",
    )
    return parser


def load_config(argv: list[str] | None = None) -> Config:
    """Parse ``argv`` with the shared parser and return a :class:`Config`.

    Precedence is CLI flag > environment variable > documented default.
    """
    parser = build_arg_parser("WorkerPool distributed downloader")
    args = parser.parse_args(argv)
    return Config(
        redis_host=args.redis_host,
        redis_port=args.redis_port,
        queue_name=args.queue_name,
        log_level=args.log_level,
        dequeue_timeout=args.dequeue_timeout,
        log_format=args.log_format,
        log_file=args.log_file,
        logs_dir=args.logs_dir,
    )
