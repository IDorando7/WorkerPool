"""Worker entry point for the WorkerPool job queue.

Phase 1 demo: load configuration, set up logging, validate the Redis
connection, and dequeue one job (logging it, or noting an empty queue on
timeout). A malformed payload is logged and discarded without crashing. No
downloading. Runnable as ``python -m worker``.
"""

from __future__ import annotations

import sys

from common.config import load_config
from common.logging_setup import setup_logging
from common.messages import MessageValidationError
from common.queue import create_client, dequeue, validate_connection


def main(argv: list[str] | None = None) -> int:
    """Wire ``common/`` together to dequeue and log a single job.

    Returns ``0`` on success (including an empty queue or a discarded malformed
    message) and ``1`` when the Redis connection cannot be validated.
    """
    config = load_config(argv)
    log = setup_logging("worker", config.log_level)
    client = create_client(config)
    try:
        validate_connection(client)
    except ConnectionError as e:
        log.error("Redis connection failed: %s", e)
        return 1
    try:
        job = dequeue(client, config.queue_name, config.dequeue_timeout)
    except MessageValidationError as e:
        log.error("Discarded malformed message: %s", e)
        return 0
    if job is None:
        log.info("Queue empty (timeout)")
    else:
        log.info("Dequeued job: %s", job)
    return 0


if __name__ == "__main__":
    sys.exit(main())
