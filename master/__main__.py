"""Master entry point for the WorkerPool job queue.

Phase 1 demo: load configuration, set up logging, validate the Redis
connection, and enqueue one sample task message. No crawling. Runnable as
``python -m master``.
"""

from __future__ import annotations

import sys

from common.config import load_config
from common.logging_setup import setup_logging
from common.messages import build_message
from common.queue import create_client, enqueue, validate_connection


def main(argv: list[str] | None = None) -> int:
    """Wire ``common/`` together to enqueue a single sample job.

    Returns ``0`` on success and ``1`` when the Redis connection cannot be
    validated.
    """
    config = load_config(argv)
    log = setup_logging("master", config.log_level)
    client = create_client(config)
    try:
        validate_connection(client)
    except ConnectionError as e:
        log.error("Redis connection failed: %s", e)
        return 1
    msg = build_message("https://example.com", "downloads/example.com/index.html")
    enqueue(client, config.queue_name, msg)
    log.info("Enqueued sample job: %s", msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
