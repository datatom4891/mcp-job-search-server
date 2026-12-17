"""Unit tests for application configuration and stderr-only logging."""

import logging
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from job_search_server.config import PROJECT_ROOT, AppSettings, get_settings
from job_search_server.logging_config import configure_logging

_ENV_VARS = (
    "RAPIDAPI_KEY",
    "JSEARCH_HOST",
    "RESUME_DIR",
    "JOB_DB_PATH",
    "LOG_LEVEL",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear settings env vars and cached settings before each test."""
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    get_settings.cache_clear()


def test_defaults_without_env_file() -> None:
    settings = AppSettings(_env_file=None)

    assert settings.rapidapi_key is None
    assert settings.jsearch_host == "jsearch.p.rapidapi.com"
    assert settings.resume_dir == (PROJECT_ROOT / "data" / "resumes").resolve()
    assert settings.job_db_path == (PROJECT_ROOT / "data" / "sqlite_db" / "jobs.db").resolve()
    assert settings.log_level == "INFO"


def test_env_var_overrides_and_path_normalization(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    abs_db = (tmp_path / "custom.db").resolve()

    monkeypatch.setenv("RAPIDAPI_KEY", "  test-secret-key  ")
    monkeypatch.setenv("JSEARCH_HOST", "custom.rapidapi.com")
    monkeypatch.setenv("RESUME_DIR", "custom_resumes")
    monkeypatch.setenv("JOB_DB_PATH", str(abs_db))
    monkeypatch.setenv("LOG_LEVEL", "  debug ")

    settings = AppSettings(_env_file=None)

    assert settings.rapidapi_key is not None
    assert settings.rapidapi_key.get_secret_value() == "test-secret-key"
    assert "test-secret-key" not in repr(settings)
    assert settings.jsearch_host == "custom.rapidapi.com"
    assert settings.resume_dir == (PROJECT_ROOT / "custom_resumes").resolve()
    assert settings.job_db_path == abs_db
    assert settings.log_level == "DEBUG"


def test_blank_rapidapi_key_becomes_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAPIDAPI_KEY", "   ")
    settings = AppSettings(_env_file=None)

    assert settings.rapidapi_key is None


def test_loads_from_custom_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        (
            "RAPIDAPI_KEY=file-secret\n"
            "RESUME_DIR=resumes_from_file\n"
            "JOB_DB_PATH=db/from_file.db\n"
            "LOG_LEVEL=warning\n"
        ),
        encoding="utf-8",
    )

    settings = AppSettings(_env_file=env_file)

    assert settings.rapidapi_key is not None
    assert settings.rapidapi_key.get_secret_value() == "file-secret"
    assert settings.resume_dir == (PROJECT_ROOT / "resumes_from_file").resolve()
    assert settings.job_db_path == (PROJECT_ROOT / "db" / "from_file.db").resolve()
    assert settings.log_level == "WARNING"


@pytest.mark.parametrize("bad_level", ["VERBOSE", "TRACE", ""])
def test_invalid_log_level_raises(monkeypatch: pytest.MonkeyPatch, bad_level: str) -> None:
    monkeypatch.setenv("LOG_LEVEL", bad_level)

    with pytest.raises(ValidationError):
        AppSettings(_env_file=None)


def test_non_string_log_level_raises_validation_error() -> None:
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, log_level=123)  # type: ignore[arg-type]


@pytest.mark.parametrize("env_var", ["RESUME_DIR", "JOB_DB_PATH"])
def test_blank_paths_raise_validation_error(
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
) -> None:
    monkeypatch.setenv(env_var, "   ")

    with pytest.raises(ValidationError):
        AppSettings(_env_file=None)


def test_configure_logging_writes_only_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    logger = configure_logging("INFO")
    # Calling twice should replace handlers cleanly rather than duplicating them.
    logger = configure_logging("INFO")

    logger.info("hello stderr only")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "hello stderr only" in captured.err
    assert len(logging.getLogger().handlers) == 1
    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    assert handler.stream is sys.stderr


def test_configure_logging_invalid_level_raises() -> None:
    with pytest.raises(ValueError, match="Unsupported log level"):
        configure_logging("NOT_A_LEVEL")
