"""Download-and-save logic for the WorkerPool worker.

This module holds the pure download behaviour, kept separate from the
queue-consumption loop so it can be unit-tested offline without Redis. A job is
a Phase 1 task message (a dict with non-empty ``link`` and ``disk_path`` string
fields). :func:`download_job` fetches the content at ``link`` over HTTP and, on
a successful (2xx) response, writes it verbatim to ``disk_path``. Any failure
(non-2xx status, network error, HTTP timeout, or filesystem error) raises
:class:`DownloadError` and writes no partial result on a fetch failure.

The HTTP layer is injectable via the ``http_get`` parameter so tests can mock
it; the default wraps :func:`requests.get`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests

HttpGet = Callable[[str, float], requests.Response]
"""Callable issuing an HTTP GET: ``(url, timeout) -> requests.Response``."""


@dataclass(frozen=True)
class DownloadResult:
    """Outcome of downloading and saving one job.

    :ivar link: the URL that was fetched.
    :ivar disk_path: the path the content was (or would have been) written to.
    :ivar ok: whether the download and save succeeded.
    :ivar status_code: the HTTP status code when a response was received.
    :ivar error: a human-readable cause when ``ok`` is False.
    """

    link: str
    disk_path: str
    ok: bool
    status_code: int | None = None
    error: str | None = None


class DownloadError(Exception):
    """Raised by :func:`download_job` when a job cannot be fetched or saved.

    Carries the ``link``, the ``disk_path``, and the underlying ``cause`` so the
    consumption loop can log a clear error and continue with the next job.
    """

    def __init__(
        self,
        link: str,
        disk_path: str,
        cause: object,
    ) -> None:
        self.link = link
        self.disk_path = disk_path
        self.cause = cause
        super().__init__(f"download failed for {link!r} -> {disk_path!r}: {cause}")


def default_http_get(url: str, timeout: float) -> requests.Response:
    """Issue an HTTP GET with the given timeout using :mod:`requests`."""
    return requests.get(url, timeout=timeout)


def save_content(disk_path: str, content: bytes) -> None:
    """Write ``content`` to ``disk_path``, creating parent dirs, overwriting.

    Creates the parent directories with ``mkdir(parents=True, exist_ok=True)``
    and performs a binary write, so the stored bytes equal ``content`` exactly
    and any existing file is replaced. Propagates :class:`OSError` on failure.
    """
    path = Path(disk_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def download_job(
    job: dict,
    http_timeout: float,
    *,
    http_get: HttpGet = default_http_get,
) -> DownloadResult:
    """Download ``job['link']`` and write it to ``job['disk_path']``.

    Issues an HTTP GET to the job's ``link`` with ``http_timeout``. A status
    code in the 200-299 range is a success: the response body is written to the
    job's ``disk_path`` (creating parent directories and overwriting any
    existing file) and a :class:`DownloadResult` with ``ok=True`` is returned.

    A non-2xx status, a :class:`requests.RequestException` (network error or
    timeout), or an :class:`OSError` while writing is a failure and raises
    :class:`DownloadError`; no file is written on a fetch failure. ``http_get``
    is injectable so tests can mock the HTTP layer.
    """
    link = job["link"]
    disk_path = job["disk_path"]

    try:
        response = http_get(link, http_timeout)
    except requests.RequestException as exc:
        raise DownloadError(link, disk_path, exc) from exc

    status_code = response.status_code
    if not 200 <= status_code <= 299:
        raise DownloadError(link, disk_path, f"HTTP status {status_code}")

    try:
        save_content(disk_path, response.content)
    except OSError as exc:
        raise DownloadError(link, disk_path, exc) from exc

    return DownloadResult(
        link=link,
        disk_path=disk_path,
        ok=True,
        status_code=status_code,
    )
