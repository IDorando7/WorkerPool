"""Configuration for the WorkerPool master crawler.

Extends the Phase 1 shared CLI parser (:func:`common.config.build_arg_parser`)
with crawler-specific flags and resolves them into a :class:`CrawlerConfig`.
The shared ``--log-level`` flag (with its env-var default) is inherited rather
than redefined, so crawler and queue processes share one logging convention.
"""

from __future__ import annotations

from dataclasses import dataclass

from common.config import build_arg_parser

DEFAULT_TOP_N = 20
DEFAULT_OUT_BASE = "downloads"
DEFAULT_SOURCE = "live"
DEFAULT_HTTP_TIMEOUT = 10.0


@dataclass(frozen=True)
class CrawlerConfig:
    """Resolved configuration for one master crawler run."""

    countries: list[str]
    source: str
    local_dir: str | None
    top_n: int
    out_base: str
    log_level: str
    http_timeout: float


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
    )
