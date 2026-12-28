"""Unit tests for the Phase 6 logging/monitoring configuration.

Cover the shared logging flags added in ``common/config.py``
(``--log-format``, ``--log-file``, ``--logs-dir``) and the worker's
``--monitor-interval`` flag added in ``worker/config.py``: their built-in
defaults, their environment-variable defaults, and that an explicit CLI flag
beats the env var (precedence CLI > env > default). Also check that an invalid
``--log-format`` value exits non-zero with a message naming the option, and
that ``log_options(config)`` carries the resolved format/file/dir. All tests
run offline: no Redis, no network; env vars are injected with ``monkeypatch``.

Validates: Requirements 7.1, 7.2, 7.3, 7.4, 7.5, 8.2
"""

import pytest

from common.config import (
    DEFAULT_LOG_FILE,
    DEFAULT_LOG_FORMAT,
    DEFAULT_LOGS_DIR,
)
from worker.config import (
    DEFAULT_MONITOR_INTERVAL,
    load_worker_config,
    log_options,
)

# Environment variables this module may set, cleared before every test so the
# built-in defaults are observable regardless of the ambient shell.
_LOGGING_ENV_VARS = ("LOG_FORMAT", "LOG_FILE", "LOGS_DIR", "MONITOR_INTERVAL")


@pytest.fixture(autouse=True)
def _clear_logging_env(monkeypatch):
    """Remove the Phase 6 logging env vars so defaults are deterministic."""
    for name in _LOGGING_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


# --- Built-in defaults (no flags, no env) ---------------------------------


def test_defaults_when_no_flags_or_env():
    """With no flags and no env, the documented built-in defaults apply."""
    config = load_worker_config([])

    assert config.log_format == DEFAULT_LOG_FORMAT
    assert config.log_file == DEFAULT_LOG_FILE
    assert config.logs_dir == DEFAULT_LOGS_DIR
    assert config.monitor_interval == DEFAULT_MONITOR_INTERVAL


# --- Environment-variable defaults ----------------------------------------


def test_env_supplies_defaults(monkeypatch):
    """When set and no flag is passed, env vars supply each value."""
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.setenv("LOG_FILE", "true")
    monkeypatch.setenv("LOGS_DIR", "env-logs")
    monkeypatch.setenv("MONITOR_INTERVAL", "2.5")

    config = load_worker_config([])

    assert config.log_format == "json"
    assert config.log_file is True
    assert config.logs_dir == "env-logs"
    assert config.monitor_interval == 2.5


# --- CLI beats env (precedence CLI > env > default) -----------------------


def test_cli_flag_beats_env_for_log_format(monkeypatch):
    """An explicit --log-format overrides the LOG_FORMAT env var."""
    monkeypatch.setenv("LOG_FORMAT", "json")

    config = load_worker_config(["--log-format", "plain"])

    assert config.log_format == "plain"


def test_cli_flag_beats_env_for_log_file(monkeypatch):
    """An explicit --log-file overrides a falsey LOG_FILE env var."""
    monkeypatch.setenv("LOG_FILE", "false")

    config = load_worker_config(["--log-file"])

    assert config.log_file is True


def test_cli_flag_beats_env_for_logs_dir(monkeypatch):
    """An explicit --logs-dir overrides the LOGS_DIR env var."""
    monkeypatch.setenv("LOGS_DIR", "env-logs")

    config = load_worker_config(["--logs-dir", "cli-logs"])

    assert config.logs_dir == "cli-logs"


def test_cli_flag_beats_env_for_monitor_interval(monkeypatch):
    """An explicit --monitor-interval overrides the MONITOR_INTERVAL env var."""
    monkeypatch.setenv("MONITOR_INTERVAL", "2.5")

    config = load_worker_config(["--monitor-interval", "0.1"])

    assert config.monitor_interval == 0.1


# --- Invalid log format exits non-zero naming the option ------------------


def test_invalid_log_format_exits_non_zero_naming_option(capsys):
    """An invalid --log-format value exits non-zero; stderr names the option."""
    with pytest.raises(SystemExit) as exc_info:
        load_worker_config(["--log-format", "xml"])

    # argparse exits with a non-zero status on an invalid choice.
    assert exc_info.value.code != 0

    stderr = capsys.readouterr().err
    assert "--log-format" in stderr


# --- log_options carries the resolved logging fields ----------------------


def test_log_options_carries_resolved_fields():
    """log_options packages the resolved format/file/dir for setup_logging."""
    config = load_worker_config(
        ["--log-format", "json", "--log-file", "--logs-dir", "cli-logs"]
    )

    options = log_options(config)

    assert options == {
        "log_format": "json",
        "log_file": True,
        "logs_dir": "cli-logs",
    }
