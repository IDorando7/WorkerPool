"""Configuration for the WorkerPool worker.

Extends the Phase 1 shared CLI parser (:func:`common.config.build_arg_parser`)
with the worker's HTTP-timeout flag and resolves it into a :class:`WorkerConfig`.
The shared connection, queue, log-level, and dequeue flags (with their env-var
defaults) are inherited rather than redefined, so worker and master share one
configuration convention and the shared parser stays unchanged.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from common.config import Config, build_arg_parser

DEFAULT_HTTP_TIMEOUT = 10.0


@dataclass(frozen=True)
class WorkerConfig(Config):
    """Resolved configuration for one worker process.

    Carries the inherited Phase 1 connection and dequeue fields (so
    :func:`common.queue.create_client` works unchanged) plus the worker's
    per-request HTTP timeout in seconds.
    """

    http_timeout: float = DEFAULT_HTTP_TIMEOUT


def load_worker_config(argv: list[str] | None = None) -> WorkerConfig:
    """Extend the Phase 1 shared parser with ``--http-timeout`` and parse ``argv``.

    Returns a frozen :class:`WorkerConfig`. Precedence is CLI flag >
    environment variable (``HTTP_TIMEOUT``) > documented default (10.0),
    consistent with :mod:`common.config`. Reuses
    :func:`common.config.build_arg_parser`, so the inherited connection and
    dequeue flags and their env defaults are unchanged.
    """
    parser = build_arg_parser("WorkerPool worker")
    parser.add_argument(
        "--http-timeout",
        type=float,
        default=float(os.environ.get("HTTP_TIMEOUT", DEFAULT_HTTP_TIMEOUT)),
        help="Per-request HTTP timeout in seconds (env HTTP_TIMEOUT, default %(default)r).",
    )

    args = parser.parse_args(argv)

    return WorkerConfig(
        redis_host=args.redis_host,
        redis_port=args.redis_port,
        queue_name=args.queue_name,
        log_level=args.log_level,
        dequeue_timeout=args.dequeue_timeout,
        http_timeout=args.http_timeout,
    )
