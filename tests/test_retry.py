"""Tests for the retry-with-backoff driver (worker/retry.py).

All tests run offline: the HTTP layer is a stub getter, ``save_content`` is
mocked so no file is written, and ``sleep`` is a no-op recorder so no real
backoff delay is incurred.
"""

import logging
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import worker.download as download_mod
from worker.download import DownloadError, DownloadResult
from worker.retry import RetryPolicy, download_with_retry


# --- test doubles ---------------------------------------------------------


class SequencedGetter:
    """A stub ``http_get`` returning queued statuses, recording each call.

    Each call pops the next status code from ``statuses`` (reusing the last one
    once the queue is exhausted) and returns a minimal response object. The
    recorded ``calls`` let a test assert the exact number of download attempts.
    """

    def __init__(self, statuses: list[int], content: bytes = b"<html>ok</html>"):
        self._statuses = list(statuses)
        self._content = content
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float):
        self.calls.append((url, timeout))
        index = min(len(self.calls) - 1, len(self._statuses) - 1)
        status = self._statuses[index]
        return _FakeResponse(status, self._content)


class _FakeResponse:
    """A minimal stand-in for ``requests.Response``."""

    def __init__(self, status_code: int, content: bytes):
        self.status_code = status_code
        self.content = content


def _make_http_get(success_on: int | None, counter: list[int]):
    """Build an ``http_get`` that succeeds on the ``success_on``-th call.

    Each call increments ``counter[0]``. The call whose 1-based index equals
    ``success_on`` returns a 200 response; every other call returns a non-2xx
    response so :func:`download_job` raises :class:`DownloadError`. When
    ``success_on`` is ``None`` the download never succeeds.
    """

    def http_get(url: str, timeout: float) -> _FakeResponse:
        counter[0] += 1
        if success_on is not None and counter[0] == success_on:
            return _FakeResponse(200, b"<html>ok</html>")
        return _FakeResponse(503, b"fail")

    return http_get


@pytest.fixture
def no_sleep():
    """A ``sleep`` double that records delays instead of waiting."""
    delays: list[float] = []
    return delays, delays.append


@pytest.fixture
def recorded_saves(monkeypatch):
    """Patch ``save_content`` so downloads write no file; record its calls.

    The retry driver calls ``download_job``, which calls
    ``worker.download.save_content``. Patching it keeps the suite offline and
    lets a test assert whether (and how often) a successful save happened.
    """
    saves: list[tuple[str, bytes]] = []
    monkeypatch.setattr(
        download_mod,
        "save_content",
        lambda disk_path, content: saves.append((disk_path, content)),
    )
    return saves


JOB = {"link": "https://example.com/page.html", "disk_path": "/tmp/out/page.html"}


# --- fail-then-succeed ----------------------------------------------------


def test_fail_then_succeed_saves_once_in_exactly_two_attempts(
    no_sleep, recorded_saves
):
    """One failure then success: two attempts, one saved result, ok=True."""
    _, sleep = no_sleep
    getter = SequencedGetter([500, 200])
    policy = RetryPolicy(max_attempts=3, base_delay=0.5)

    result = download_with_retry(
        JOB, 10.0, policy, http_get=getter, sleep=sleep
    )

    assert isinstance(result, DownloadResult)
    assert result.ok is True
    assert result.link == JOB["link"]
    assert len(getter.calls) == 2  # exactly two download attempts
    assert len(recorded_saves) == 1  # the successful attempt saved once
    assert recorded_saves[0][0] == JOB["disk_path"]


# --- always-fail ----------------------------------------------------------


def test_always_fail_exhausts_attempts_reraises_and_writes_no_file(
    no_sleep, recorded_saves
):
    """Every attempt fails: max_attempts tries, last error raised, no save."""
    _, sleep = no_sleep
    getter = SequencedGetter([503])
    policy = RetryPolicy(max_attempts=3, base_delay=0.5)

    with pytest.raises(DownloadError) as excinfo:
        download_with_retry(JOB, 10.0, policy, http_get=getter, sleep=sleep)

    assert excinfo.value.link == JOB["link"]
    assert len(getter.calls) == 3  # exactly max_attempts attempts
    assert recorded_saves == []  # fetch never succeeded, so no file written


# --- retry logging --------------------------------------------------------


def test_retry_is_logged_with_link_and_attempt_number(
    no_sleep, recorded_saves, caplog
):
    """A retry logs the job link and the failing attempt number."""
    _, sleep = no_sleep
    getter = SequencedGetter([500, 200])
    policy = RetryPolicy(max_attempts=3, base_delay=0.5)
    log = logging.getLogger("worker.retry.test")

    with caplog.at_level(logging.WARNING, logger=log.name):
        download_with_retry(
            JOB, 10.0, policy, http_get=getter, sleep=sleep, log=log
        )

    retry_records = [r for r in caplog.records if JOB["link"] in r.getMessage()]
    assert retry_records, "expected a retry log mentioning the job link"
    message = retry_records[0].getMessage()
    assert JOB["link"] in message
    assert "1" in message  # the first (failed) attempt number


# --- Property 2: backoff sequence and count (task 3.2) --------------------
# Self-contained imports and helpers so this block is independent of the
# shared module header (which tasks 3.1/3.3 also edit).
import tempfile as _p2_tempfile
from pathlib import Path as _P2Path

from hypothesis import given as _p2_given
from hypothesis import settings as _p2_settings
from hypothesis import strategies as _p2_st


class _P2Response:
    """Minimal ``requests.Response`` stand-in for the backoff property test."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.content = b""


def _p2_http_get(success_on, counter):
    """Stub ``http_get`` counting calls, succeeding (2xx) only on ``success_on``.

    ``success_on`` is a 1-based attempt index, or ``None`` to always fail so
    ``download_job`` raises ``DownloadError`` on every attempt.
    """

    def http_get(url: str, timeout: float) -> _P2Response:
        counter[0] += 1
        if success_on is not None and counter[0] == success_on:
            return _P2Response(200)
        return _P2Response(500)

    return http_get


@_p2_settings(max_examples=200, deadline=None)
@_p2_given(
    max_attempts=_p2_st.integers(min_value=1, max_value=20),
    base_delay=_p2_st.floats(
        min_value=0.0, max_value=1000.0, allow_nan=False, allow_infinity=False
    ),
    # success index s >= 1, or None meaning the download never succeeds.
    success_on=_p2_st.one_of(
        _p2_st.none(), _p2_st.integers(min_value=1, max_value=25)
    ),
)
def test_backoff_sequence_and_count_are_deterministic(
    max_attempts: int, base_delay: float, success_on
) -> None:
    """Recorded sleeps are ``[base_delay * 2**(k-1) for k in 1..attempts-1]``.

    There is exactly one fewer sleep than attempts made, the delays grow
    geometrically, and no sleep follows the final attempt. Maps to design
    Property 2.

    **Validates: Requirements 1.2, 1.5, 2.4**
    """
    counter = [0]
    sleeps: list[float] = []
    http_get = _p2_http_get(success_on, counter)
    policy = RetryPolicy(max_attempts=max_attempts, base_delay=base_delay)

    with _p2_tempfile.TemporaryDirectory() as tmp:
        job = {
            "link": "http://example.test/page",
            "disk_path": str(_P2Path(tmp) / "out.html"),
        }

        succeeds = success_on is not None and success_on <= max_attempts
        attempts_used = (
            min(success_on, max_attempts) if success_on is not None else max_attempts
        )

        if succeeds:
            download_with_retry(
                job,
                http_timeout=1.0,
                policy=policy,
                http_get=http_get,
                sleep=sleeps.append,
            )
        else:
            with pytest.raises(DownloadError):
                download_with_retry(
                    job,
                    http_timeout=1.0,
                    policy=policy,
                    http_get=http_get,
                    sleep=sleeps.append,
                )

        expected = [base_delay * 2 ** (k - 1) for k in range(1, attempts_used)]
        # One fewer sleep than attempts: none after the final attempt.
        assert len(sleeps) == attempts_used - 1
        assert sleeps == expected
