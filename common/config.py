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


@dataclass(frozen=True)
class Config:
    """Resolved configuration for a master or worker process."""

    redis_host: str = DEFAULT_REDIS_HOST
    redis_port: int = DEFAULT_REDIS_PORT
    queue_name: str = DEFAULT_QUEUE_NAME
    log_level: str = DEFAULT_LOG_LEVEL
    dequeue_timeout: int = DEFAULT_DEQUEUE_TIMEOUT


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
    )
