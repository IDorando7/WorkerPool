"""Configuration for the WorkerPool master crawler.

Extends the Phase 1 shared CLI parser (:func:`common.config.build_arg_parser`)
with crawler-specific flags and resolves them into a :class:`CrawlerConfig`.
The shared ``--log-level`` flag (with its env-var default) is inherited rather
than redefined, so crawler and queue processes share one logging convention.
"""

from __future__ import annotations

from dataclasses import dataclass

from common.config import (
    DEFAULT_LOG_FILE,
    DEFAULT_LOG_FORMAT,
    DEFAULT_LOGS_DIR,
    DEFAULT_QUEUE_NAME,
    DEFAULT_REDIS_HOST,
    DEFAULT_REDIS_PORT,
    build_arg_parser,
)
from master.enqueue import RetryPolicy

DEFAULT_TOP_N = 20
DEFAULT_OUT_BASE = "downloads"
DEFAULT_SOURCE = "live"
DEFAULT_HTTP_TIMEOUT = 10.0
DEFAULT_ENQUEUE_RETRIES = 3
DEFAULT_RETRY_BACKOFF = 0.5


@dataclass(frozen=True)
class CrawlerConfig:
    """Resolved configuration for one master crawler run.

    Carries the Phase 2 crawler settings plus the inherited Phase 1 connection
    fields (``redis_host``, ``redis_port``, ``queue_name``) so
    :func:`common.queue.create_client` works unchanged, the shared Phase 6
    logging fields (``log_format``/``log_file``/``logs_dir``), and the Phase 3
    enqueue flags (``no_enqueue``, ``enqueue_retries``, ``retry_backoff``).
    """

    countries: list[str]
    source: str
    local_dir: str | None
    top_n: int
    out_base: str
    log_level: str
    http_timeout: float
    redis_host: str = DEFAULT_REDIS_HOST
    redis_port: int = DEFAULT_REDIS_PORT
    queue_name: str = DEFAULT_QUEUE_NAME
    log_format: str = DEFAULT_LOG_FORMAT
    log_file: bool = DEFAULT_LOG_FILE
    logs_dir: str = DEFAULT_LOGS_DIR
    no_enqueue: bool = False
    enqueue_retries: int = DEFAULT_ENQUEUE_RETRIES
    retry_backoff: float = DEFAULT_RETRY_BACKOFF


def retry_policy_of(config: CrawlerConfig) -> RetryPolicy:
    """Build a :class:`~master.enqueue.RetryPolicy` from ``config``.

    Maps the two enqueue retry fields onto the policy: ``enqueue_retries``
    becomes the total attempts per task and ``retry_backoff`` the base backoff
    delay in seconds.
    """
    return RetryPolicy(
        max_attempts=config.enqueue_retries,
        base_delay=config.retry_backoff,
    )


def load_crawler_config(argv: list[str] | None = None) -> CrawlerConfig:
    """Extend the Phase 1 shared parser with crawler flags and return a config.

    Parses ``argv`` (defaulting to ``sys.argv[1:]``) and returns a frozen
    :class:`CrawlerConfig`. ``--country`` is repeatable and each value may be a
    comma-separated list; the values are flattened in order, stripped, and
    empties dropped (duplicates are preserved here and removed later in the
    crawler). Invalid invocations exit non-zero via :meth:`argparse.error`:
    when no country is given, or when ``--source local`` is set without
    ``--local-dir``.
    """
    parser = build_arg_parser("WorkerPool master crawler")
    parser.add_argument(
        "--country",
        action="append",
        default=None,
        help=(
            "Country code to crawl; repeatable and comma-separated "
            "(e.g. --country ro,fr --country de). At least one required."
        ),
    )
    parser.add_argument(
        "--source",
        choices=["live", "local"],
        default=DEFAULT_SOURCE,
        help="Where ranking pages come from (default %(default)r).",
    )
    parser.add_argument(
        "--local-dir",
        default=None,
        help="Directory of saved pages, required when --source local.",
    )
    parser.add_argument(
        "--top-n",
        type=int,
        default=DEFAULT_TOP_N,
        help="Number of top links kept per country (default %(default)r).",
    )
    parser.add_argument(
        "--out-base",
        default=DEFAULT_OUT_BASE,
        help="Base directory for generated disk paths (default %(default)r).",
    )
    parser.add_argument(
        "--http-timeout",
        type=float,
        default=DEFAULT_HTTP_TIMEOUT,
        help="Per-request HTTP timeout in seconds (default %(default)r).",
    )
    parser.add_argument(
        "--no-enqueue",
        action="store_true",
        help="Crawl and summarize only; skip pushing tasks to Redis.",
    )
    parser.add_argument(
        "--enqueue-retries",
        type=int,
        default=DEFAULT_ENQUEUE_RETRIES,
        help="Total attempts per task when enqueueing (default %(default)r).",
    )
    parser.add_argument(
        "--retry-backoff",
        type=float,
        default=DEFAULT_RETRY_BACKOFF,
        help="Base backoff delay in seconds between retries (default %(default)r).",
    )

    args = parser.parse_args(argv)

    countries: list[str] = []
    for value in args.country or []:
        for part in value.split(","):
            stripped = part.strip()
            if stripped:
                countries.append(stripped)
    if not countries:
        parser.error("at least one --country is required")

    if args.source == "local" and args.local_dir is None:
        parser.error("--local-dir is required when --source local")

    return CrawlerConfig(
        countries=countries,
        source=args.source,
        local_dir=args.local_dir,
        top_n=args.top_n,
        out_base=args.out_base,
        log_level=args.log_level,
        http_timeout=args.http_timeout,
        redis_host=args.redis_host,
        redis_port=args.redis_port,
        queue_name=args.queue_name,
        log_format=args.log_format,
        log_file=args.log_file,
        logs_dir=args.logs_dir,
        no_enqueue=args.no_enqueue,
        enqueue_retries=args.enqueue_retries,
        retry_backoff=args.retry_backoff,
    )
