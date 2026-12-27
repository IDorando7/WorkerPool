"""Retry-with-backoff driver for the WorkerPool worker.

Phase 4's :func:`worker.download.download_job` performs a single download
attempt and raises :class:`worker.download.DownloadError` on any failure. This
module wraps it with bounded retries and exponential backoff so a transient
network error or HTTP timeout is retried before the job is treated as a
permanent failure.

The shape mirrors Phase 3's ``master/enqueue.py`` retry helper (a frozen
:class:`RetryPolicy`, an injectable ``sleep``, and ``base_delay * 2**(k-1)``
backoff) for consistency, but this module imports nothing from ``master``. The
``http_get`` and ``sleep`` dependencies are injectable so tests run offline with
a mocked HTTP layer and no real delay.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from worker.download import (
    DownloadError,
    DownloadResult,
    HttpGet,
    default_http_get,
    download_job,
)


@dataclass(frozen=True)
class RetryPolicy:
    """How many times to try each download and how long to back off.

    :ivar max_attempts: total tries per job; ``1`` means no retry. Must be
        ``>= 1``.
    :ivar base_delay: seconds; the delay before retry ``k`` is
        ``base_delay * 2**(k-1)`` (k starting at 1).
    :raises ValueError: if ``max_attempts`` is less than 1.
    """

    max_attempts: int
    base_delay: float

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError(
                f"max_attempts must be >= 1, got {self.max_attempts}"
            )


def download_with_retry(
    job: dict,
    http_timeout: float,
    policy: RetryPolicy,
    *,
    http_get: HttpGet = default_http_get,
    sleep: Callable[[float], None] = time.sleep,
    log: logging.Logger | None = None,
) -> DownloadResult:
    """Download ``job`` retrying on :class:`DownloadError` with backoff.

    Calls :func:`worker.download.download_job` up to ``policy.max_attempts``
    times and returns the :class:`DownloadResult` from the first success. On a
    :class:`DownloadError` the job is retried: before retry ``k`` (k starting at
    1) the driver sleeps ``policy.base_delay * 2**(k-1)`` seconds using
    ``sleep``, and it never sleeps after the final attempt. When
    ``policy.max_attempts == 1`` the download is attempted exactly once with no
    sleep. If every attempt fails, the last :class:`DownloadError` is re-raised.

    When ``log`` is provided, each retry is logged with the job's ``link`` and
    the attempt number. ``http_get`` and ``sleep`` are injectable so tests can
    mock the HTTP layer and incur no real delay.
    """
    last_error: DownloadError | None = None
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return download_job(job, http_timeout, http_get=http_get)
        except DownloadError as exc:
            last_error = exc
            if attempt < policy.max_attempts:
                if log is not None:
                    log.warning(
                        "Retrying %s after failed attempt %d/%d",
                        job["link"],
                        attempt,
                        policy.max_attempts,
                    )
                sleep(policy.base_delay * 2 ** (attempt - 1))
    assert last_error is not None  # loop runs >= 1 time, so this is set
    raise last_error
