"""Unit tests for the download-and-save logic (worker/download.py).

Uses a mocked HTTP getter and ``tmp_path`` so the suite runs offline, with no
network and no live Redis. Covers a successful download (bytes written, parent
directories created), overwrite of an existing file, non-2xx status, network
error / timeout, a filesystem write error, and the HTTP timeout pass-through.

Validates: Requirements 9.1, 9.2, 9.3, 9.4, 9.5, 9.8, 3.2, 4.3, 4.5
"""

import pytest
import requests

from worker.download import DownloadError, DownloadResult, download_job


class FakeResponse:
    """A minimal stand-in for ``requests.Response`` carrying a status and body."""

    def __init__(self, status_code: int, content: bytes):
        self.status_code = status_code
        self.content = content


class RecordingGetter:
    """A mocked ``http_get`` returning a fixed response and recording its call.

    Records the ``url`` and ``timeout`` of the single call so tests can assert
    the configured HTTP timeout is passed through to the HTTP layer.
    """

    def __init__(self, response: FakeResponse):
        self._response = response
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float) -> FakeResponse:
        self.calls.append((url, timeout))
        return self._response


class RaisingGetter:
    """A mocked ``http_get`` that raises a given exception when called."""

    def __init__(self, exc: Exception):
        self._exc = exc
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float):
        self.calls.append((url, timeout))
        raise self._exc


def make_job(disk_path: str, link: str = "https://example.com/page.html") -> dict:
    """Return a Phase 1 task message pointing at ``disk_path``."""
    return {"link": link, "disk_path": str(disk_path)}


# --- success --------------------------------------------------------------


def test_download_success_writes_bytes_and_creates_parent_dirs(tmp_path):
    content = b"<html><body>hello</body></html>"
    disk_path = tmp_path / "downloads" / "country" / "page.html"
    getter = RecordingGetter(FakeResponse(200, content))
    job = make_job(disk_path)

    result = download_job(job, 10.0, http_get=getter)

    assert isinstance(result, DownloadResult)
    assert result.ok is True
    assert result.status_code == 200
    assert result.link == job["link"]
    assert result.disk_path == job["disk_path"]
    # The missing parent directories were created and the bytes stored verbatim.
    assert disk_path.exists()
    assert disk_path.read_bytes() == content


# --- overwrite ------------------------------------------------------------


def test_download_overwrites_existing_file(tmp_path):
    disk_path = tmp_path / "page.html"
    disk_path.write_bytes(b"old contents")
    new_content = b"fresh download"
    getter = RecordingGetter(FakeResponse(200, new_content))

    download_job(make_job(disk_path), 10.0, http_get=getter)

    assert disk_path.read_bytes() == new_content


# --- non-2xx status -------------------------------------------------------


def test_download_non_2xx_status_raises_and_writes_no_file(tmp_path):
    disk_path = tmp_path / "missing" / "page.html"
    getter = RecordingGetter(FakeResponse(404, b"not found"))
    job = make_job(disk_path)

    with pytest.raises(DownloadError) as excinfo:
        download_job(job, 10.0, http_get=getter)

    assert excinfo.value.link == job["link"]
    assert "404" in str(excinfo.value)
    assert not disk_path.exists()


# --- network error / timeout ----------------------------------------------


@pytest.mark.parametrize(
    "exc",
    [requests.ConnectionError("refused"), requests.Timeout("timed out")],
)
def test_download_request_exception_raises_and_writes_no_file(tmp_path, exc):
    disk_path = tmp_path / "page.html"
    getter = RaisingGetter(exc)
    job = make_job(disk_path)

    with pytest.raises(DownloadError) as excinfo:
        download_job(job, 10.0, http_get=getter)

    assert excinfo.value.link == job["link"]
    assert excinfo.value.__cause__ is exc
    assert not disk_path.exists()


# --- filesystem error -----------------------------------------------------


def test_download_filesystem_error_raises_reporting_disk_path(tmp_path):
    # Make the parent of disk_path an existing *file* so mkdir/write fails.
    parent_as_file = tmp_path / "blocker"
    parent_as_file.write_bytes(b"i am a file, not a directory")
    disk_path = parent_as_file / "page.html"
    getter = RecordingGetter(FakeResponse(200, b"content"))
    job = make_job(disk_path)

    with pytest.raises(DownloadError) as excinfo:
        download_job(job, 10.0, http_get=getter)

    assert excinfo.value.disk_path == job["disk_path"]
    assert isinstance(excinfo.value.__cause__, OSError)
    # The blocking file is untouched; no page file was created under it.
    assert parent_as_file.read_bytes() == b"i am a file, not a directory"


# --- timeout pass-through -------------------------------------------------


def test_download_passes_configured_http_timeout_to_getter(tmp_path):
    disk_path = tmp_path / "page.html"
    getter = RecordingGetter(FakeResponse(200, b"content"))
    job = make_job(disk_path)

    download_job(job, 7.5, http_get=getter)

    assert getter.calls == [(job["link"], 7.5)]
