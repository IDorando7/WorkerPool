"""Configuration for the WorkerPool worker.

Extends the Phase 1 shared CLI parser (:func:`common.config.build_arg_parser`)
with the worker's HTTP-timeout flag (Phase 4) and the Phase 5 retry and
worker-id flags, then resolves them into a :class:`WorkerConfig`. The shared
connection, queue, log-level, and dequeue flags (with their env-var defaults)
are inherited rather than redefined, so worker and master share one
configuration convention and the shared parser stays unchanged.
"""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass

from common.config import Config, build_arg_parser

DEFAULT_HTTP_TIMEOUT = 10.0
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_RETRY_BASE_DELAY = 0.5
DEFAULT_MONITOR_INTERVAL = 0.0


def _default_worker_id() -> str:
    """Return the built-in default worker id: ``hostname:pid``.

    Used when neither ``--worker-id`` nor the ``WORKER_ID`` environment
    variable is set, giving each worker process a distinct identity for its
    per-worker in-progress list.
    """
    return f"{socket.gethostname()}:{os.getpid()}"


@dataclass(frozen=True)
class WorkerConfig(Config):
    """Resolved configuration for one worker process.

    Carries the inherited Phase 1 connection and dequeue fields (so
    :func:`common.queue.create_client` works unchanged) along with the shared
    Phase 6 logging fields (``log_format``/``log_file``/``logs_dir``), the
    Phase 4 per-request HTTP timeout, the Phase 5 retry policy and per-worker
    identity, and the Phase 6 periodic-monitor interval.
    """

    http_timeout: float = DEFAULT_HTTP_TIMEOUT
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    retry_base_delay: float = DEFAULT_RETRY_BASE_DELAY
    worker_id: str = ""
    monitor_interval: float = DEFAULT_MONITOR_INTERVAL


def load_worker_config(argv: list[str] | None = None) -> WorkerConfig:
    """Extend the Phase 1 shared parser with the worker flags and parse ``argv``.

    Adds ``--http-timeout`` (Phase 4) plus ``--max-attempts``,
    ``--retry-base-delay``, and ``--worker-id`` (Phase 5) and
    ``--monitor-interval`` (Phase 6); the shared Phase 6 logging flags
    (``--log-format``/``--log-file``/``--logs-dir``) come from the shared
    parser. Returns a frozen :class:`WorkerConfig`. For every flag the
    precedence is CLI flag >
    environment variable > documented default, consistent with
    :mod:`common.config`; env values are injected as ``argparse`` defaults so
    this precedence falls out naturally. Reuses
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
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=int(os.environ.get("MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS)),
        help="Maximum download attempts per job (env MAX_ATTEMPTS, default %(default)r).",
    )
    parser.add_argument(
        "--retry-base-delay",
        type=float,
        default=float(os.environ.get("RETRY_BASE_DELAY", DEFAULT_RETRY_BASE_DELAY)),
        help="Base seconds for exponential backoff between retries "
        "(env RETRY_BASE_DELAY, default %(default)r).",
    )
    parser.add_argument(
        "--worker-id",
        default=os.environ.get("WORKER_ID", _default_worker_id()),
        help="Identity for this worker's in-progress list "
        "(env WORKER_ID, default 'hostname:pid').",
    )
    parser.add_argument(
        "--monitor-interval",
        type=float,
        default=float(os.environ.get("MONITOR_INTERVAL", DEFAULT_MONITOR_INTERVAL)),
        help="Seconds between periodic run-counter log lines; 0 disables "
        "periodic monitoring (env MONITOR_INTERVAL, default %(default)r).",
    )

    args = parser.parse_args(argv)

    return WorkerConfig(
        redis_host=args.redis_host,
        redis_port=args.redis_port,
        queue_name=args.queue_name,
        log_level=args.log_level,
        dequeue_timeout=args.dequeue_timeout,
        log_format=args.log_format,
        log_file=args.log_file,
        logs_dir=args.logs_dir,
        http_timeout=args.http_timeout,
        max_attempts=args.max_attempts,
        retry_base_delay=args.retry_base_delay,
        worker_id=args.worker_id,
        monitor_interval=args.monitor_interval,
    )


def log_options(config: WorkerConfig) -> dict:
    """Package the resolved logging fields as :func:`setup_logging` kwargs.

    Returns a dict with ``log_format``, ``log_file``, and ``logs_dir`` suitable
    for splatting into :func:`common.logging_setup.setup_logging`, keeping the
    worker main free of the field-to-keyword mapping.
    """
    return {
        "log_format": config.log_format,
        "log_file": config.log_file,
        "logs_dir": config.logs_dir,
    }


def inprogress_name(config: WorkerConfig) -> str:
    """Return the Redis key for this worker's per-worker in-progress list.

    Derived from the queue name and the worker id so that distinct workers use
    distinct in-progress lists, keeping their claimed jobs isolated.
    """
    return f"{config.queue_name}:inprogress:{config.worker_id}"
