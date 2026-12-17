"""Application configuration loaded from environment variables and `.env`."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve repository root so relative paths stay stable regardless of working directory.
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class AppSettings(BaseSettings):
    """Typed runtime settings for the Job Search MCP server."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # RapidAPI / JSearch credentials and host
    rapidapi_key: SecretStr | None = None
    jsearch_host: str = "jsearch.p.rapidapi.com"

    # Local filesystem paths (accepts absolute paths or paths relative to PROJECT_ROOT)
    resume_dir: Path = PROJECT_ROOT / "data" / "resumes"
    job_db_path: Path = PROJECT_ROOT / "data" / "sqlite_db" / "jobs.db"

    # Logging level (always routed to stderr for MCP stdio safety)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @field_validator("rapidapi_key", mode="before")
    @classmethod
    def empty_secret_to_none(cls, v: object) -> object:
        """Treat blank API key strings as unset (`None`) and trim whitespace."""
        if isinstance(v, str):
            stripped = v.strip()
            return stripped or None
        return v

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, v: object) -> object:
        """Accept case-insensitive log level strings from environment variables."""
        if isinstance(v, str):
            return v.strip().upper()
        return v

    @field_validator("resume_dir", "job_db_path", mode="before")
    @classmethod
    def reject_blank_paths(cls, v: object) -> object:
        """Prevent empty env values from silently resolving to the project root."""
        if isinstance(v, str) and not v.strip():
            raise ValueError("Path setting must not be blank.")
        return v

    @field_validator("resume_dir", "job_db_path", mode="after")
    @classmethod
    def normalize_paths(cls, v: Path) -> Path:
        """Expand `~` and anchor relative paths to `PROJECT_ROOT`."""
        expanded = v.expanduser()
        if not expanded.is_absolute():
            expanded = PROJECT_ROOT / expanded
        return expanded.resolve()


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    """Return cached application settings."""
    return AppSettings()
