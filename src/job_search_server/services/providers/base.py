"""Provider protocol and domain exceptions for external job search APIs."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from job_search_server.schemas import JobRecord, SearchFilters


class ProviderError(Exception):
    """Base exception for errors raised by an external job search provider."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ProviderAuthError(ProviderError):
    """Raised when provider credentials are missing, invalid, or forbidden (e.g., 401/403)."""


class ProviderRateLimitError(ProviderError):
    """Raised when the provider rejects a request due to rate limits or quota (e.g., 429)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = 429,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.retry_after = retry_after


class ProviderUnavailableError(ProviderError):
    """Raised on network failures, timeouts, malformed payloads, or 5xx responses after retries."""


@runtime_checkable
class JobSearchProvider(Protocol):
    """Structural interface implemented by job search API providers (e.g., JSearch)."""

    @property
    def source_name(self) -> str:
        """Short stable identifier for this provider (stored in `source` columns)."""
        ...

    async def search(self, filters: SearchFilters) -> list[JobRecord]:
        """Fetch job listings matching `filters` and return canonical `JobRecord` objects."""
        ...
