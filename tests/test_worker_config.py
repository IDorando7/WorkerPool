"""Unit tests for the Phase 5 worker configuration (worker/config.py).

Cover the three new flags (``--max-attempts``, ``--retry-base-delay``,
``--worker-id``): their built-in defaults, their environment-variable defaults,
and that an explicit CLI flag beats the env var (precedence CLI > env >
default). Also check that the default ``worker_id`` is non-empty and that
distinct worker ids yield distinct ``inprogress_name`` values, so competing
workers keep isolated in-progress lists. All tests run offline: no Redis, no
network; env vars are injected with ``monkeypatch``.

Validates: Requirements 2.1, 2.2, 2.3, 7.2, 7.4, 10.1
"""

import pytest

from worker.config import (
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_RETRY_BASE_DELAY,
    inprogress_name,
    load_worker_config,
)

# Environment variables this module may set, cleared before every test so the
# built-in defaults are observable regardless of the ambient shell.
_WORKER_ENV_VARS = ("MAX_ATTEMPTS", "RETRY_BASE_DELAY", "WORKER_ID")


@pytest.fixture(autouse=True)
def _clear_worker_env(monkeypatch):
    """Remove the Phase 5 worker env vars so defaults are deterministic."""
    for name in _WORKER_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


# --- Built-in defaults (no flags, no env) ---------------------------------


def test_defaults_when_no_flags_or_env():
    """With no flags and no env, the documented built-in defaults apply."""
    config = load_worker_config([])

    assert config.max_attempts == DEFAULT_MAX_ATTEMPTS
    assert config.retry_base_delay == DEFAULT_RETRY_BASE_DELAY


# --- Environment-variable defaults ----------------------------------------


def test_env_supplies_defaults(monkeypatch):
    """When set and no flag is passed, env vars supply each value."""
    monkeypatch.setenv("MAX_ATTEMPTS", "7")
    monkeypatch.setenv("RETRY_BASE_DELAY", "1.25")
    monkeypatch.setenv("WORKER_ID", "worker-from-env")

    config = load_worker_config([])

    assert config.max_attempts == 7
    assert config.retry_base_delay == 1.25
    assert config.worker_id == "worker-from-env"


# --- CLI beats env (precedence CLI > env > default) -----------------------


def test_cli_flag_beats_env_for_max_attempts(monkeypatch):
    """An explicit --max-attempts overrides the MAX_ATTEMPTS env var."""
    monkeypatch.setenv("MAX_ATTEMPTS", "7")

    config = load_worker_config(["--max-attempts", "2"])

    assert config.max_attempts == 2


def test_cli_flag_beats_env_for_retry_base_delay(monkeypatch):
    """An explicit --retry-base-delay overrides the RETRY_BASE_DELAY env var."""
    monkeypatch.setenv("RETRY_BASE_DELAY", "1.25")

    config = load_worker_config(["--retry-base-delay", "0.1"])

    assert config.retry_base_delay == 0.1


def test_cli_flag_beats_env_for_worker_id(monkeypatch):
    """An explicit --worker-id overrides the WORKER_ID env var."""
    monkeypatch.setenv("WORKER_ID", "worker-from-env")

    config = load_worker_config(["--worker-id", "worker-from-cli"])

    assert config.worker_id == "worker-from-cli"


# --- Default worker id and in-progress list isolation ---------------------


def test_default_worker_id_is_non_empty():
    """Without a flag or env var, worker_id defaults to a non-empty identity."""
    config = load_worker_config([])

    assert config.worker_id
    assert isinstance(config.worker_id, str)


def test_distinct_worker_ids_yield_distinct_inprogress_names():
    """Different worker ids map to different in-progress lists (isolation)."""
    config_a = load_worker_config(["--worker-id", "worker-a"])
    config_b = load_worker_config(["--worker-id", "worker-b"])

    name_a = inprogress_name(config_a)
    name_b = inprogress_name(config_b)

    assert name_a != name_b
    # Each name is derived from the shared queue name plus the worker id.
    assert config_a.worker_id in name_a
    assert config_b.worker_id in name_b
    assert name_a.startswith(config_a.queue_name)
