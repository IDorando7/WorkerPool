"""Redis queue wrapper for the WorkerPool job queue.

A thin set of functions over the ``redis`` client backing a single Redis list
used as a FIFO job queue. The master pushes jobs with ``LPUSH`` (``enqueue``)
and the worker pops them with ``BRPOP`` (``dequeue``); pushing on the left and
popping on the right gives FIFO order.

All functions work with ``str`` payloads because the client is created with
``decode_responses=True``.
"""

from __future__ import annotations

import redis

from common.config import Config
from common.messages import parse_message, serialize


def create_client(config: Config) -> redis.Redis:
    """Build a :class:`redis.Redis` from ``config`` with ``decode_responses=True``."""
    return redis.Redis(
        host=config.redis_host,
        port=config.redis_port,
        decode_responses=True,
    )


def validate_connection(client: redis.Redis) -> None:
    """Issue a ``PING`` to confirm the server is reachable.

    Raises :class:`ConnectionError` with a clear message when the ping fails
    for any reason, so callers can fail fast instead of hitting an opaque error
    on the first queue operation.
    """
    try:
        client.ping()
    except redis.RedisError as exc:
        raise ConnectionError(
            f"Could not reach Redis (PING failed): {exc}"
        ) from exc


def enqueue(client: redis.Redis, queue_name: str, message: dict) -> None:
    """Serialize ``message`` and ``LPUSH`` it onto ``queue_name``."""
    client.lpush(queue_name, serialize(message))


def dequeue(
    client: redis.Redis, queue_name: str, timeout: int = 5
) -> dict | None:
    """Pop one message from ``queue_name`` with ``BRPOP``.

    Blocks up to ``timeout`` seconds. Returns the parsed task message, or
    ``None`` when the timeout elapses on an empty queue. A
    :class:`~common.messages.MessageValidationError` from ``parse_message``
    propagates to the caller.
    """
    result = client.brpop(queue_name, timeout=timeout)
    if result is None:
        return None
    _key, payload = result
    return parse_message(payload)
