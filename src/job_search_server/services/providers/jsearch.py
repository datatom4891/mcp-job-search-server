"""RapidAPI JSearch job search provider with retry, backoff, and response normalization."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import SecretStr

from job_search_server.schemas import JobRecord, SearchFilters
from job_search_server.services.providers.base import (
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)

logger = logging.getLogger(__name__)

DEFAULT_JSEARCH_HOST = "jsearch.p.rapidapi.com"
DEFAULT_SEARCH_PATH = "/search-v2"
DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=5.0)
DEFAULT_MAX_RETRIES = 2
DEFAULT_BACKOFF_BASE_SECONDS = 1.0


def create_jsearch_http_client() -> httpx.AsyncClient:
    """Create an `httpx.AsyncClient` configured with the standard JSearch timeouts."""
    return httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)


def _clean_str(value: Any) -> str | None:
    """Return a stripped non-empty string, or `None` for blank/non-string values."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _to_float(value: Any) -> float | None:
    """Safely convert numeric salary fields to `float`."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse a numeric `Retry-After` header value in seconds, if present."""
    cleaned = _clean_str(header_value)
    if cleaned is None:
        return None
    try:
        seconds = float(cleaned)
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _extract_error_message(response: httpx.Response) -> str | None:
    """Extract a concise upstream error message from a JSON error body, if present."""
    try:
        payload = response.json()
    except ValueError:
        return None
    if isinstance(payload, dict):
        for key in ("message", "error", "detail"):
            msg = _clean_str(payload.get(key))
            if msg is not None:
                return msg
    return None


def _parse_posted_at(item: dict[str, Any]) -> datetime | None:
    """Parse JSearch posting timestamps from ISO-8601 UTC string or Unix epoch seconds."""
    iso_raw = _clean_str(item.get("job_posted_at_datetime_utc"))
    if iso_raw is not None:
        try:
            parsed = datetime.fromisoformat(iso_raw)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass

    ts_raw = item.get("job_posted_at_timestamp")
    if isinstance(ts_raw, (int, float)) and not isinstance(ts_raw, bool):
        try:
            return datetime.fromtimestamp(ts_raw, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None

    return None


def _extract_location(item: dict[str, Any]) -> str | None:
    """Build a readable location string from JSearch location fields."""
    direct = _clean_str(item.get("job_location"))
    if direct is not None:
        return direct

    parts = [
        part
        for key in ("job_city", "job_state", "job_country")
        if (part := _clean_str(item.get(key))) is not None
    ]
    return ", ".join(parts) if parts else None


def _extract_employment_type(item: dict[str, Any]) -> str | None:
    """Extract a canonical employment type string from JSearch scalar or list fields."""
    direct = _clean_str(item.get("job_employment_type"))
    if direct is not None:
        return direct

    types_list = item.get("job_employment_types")
    if isinstance(types_list, list):
        for entry in types_list:
            cleaned = _clean_str(entry)
            if cleaned is not None:
                return cleaned
    return None


def _extract_apply_url(item: dict[str, Any]) -> str | None:
    """Select the best available application URL from a JSearch job payload."""
    for key in ("job_apply_link", "job_google_link"):
        url = _clean_str(item.get(key))
        if url is not None:
            return url

    apply_options = item.get("apply_options")
    if isinstance(apply_options, list):
        for option in apply_options:
            if isinstance(option, dict):
                url = _clean_str(option.get("apply_link"))
                if url is not None:
                    return url
    return None


def normalize_jsearch_item(item: dict[str, Any], *, source: str = "jsearch") -> JobRecord:
    """Convert a single raw JSearch API result dict into a canonical `JobRecord`."""
    apply_url = _extract_apply_url(item)
    # Prefer `job_uid` (stable across requests/days in JSearch `/search-v2`) over `job_id`,
    # which embeds a volatile Google Jobs token that rotates periodically.
    external_id = (
        _clean_str(item.get("job_uid"))
        or _clean_str(item.get("job_id"))
        or apply_url
        or ""
    )
    title = _clean_str(item.get("job_title")) or "Untitled Role"
    company = _clean_str(item.get("employer_name")) or "Unknown Company"
    description = item.get("job_description")
    description_text = description.strip() if isinstance(description, str) else ""

    return JobRecord(
        source=source,
        external_id=external_id,
        title=title,
        company=company,
        location=_extract_location(item),
        is_remote=bool(item.get("job_is_remote", False)),
        employment_type=_extract_employment_type(item),
        salary_min=_to_float(item.get("job_min_salary")),
        salary_max=_to_float(item.get("job_max_salary")),
        salary_currency=_clean_str(item.get("job_salary_currency")),
        salary_period=_clean_str(item.get("job_salary_period")),
        description=description_text,
        apply_url=apply_url,
        publisher=_clean_str(item.get("job_publisher")),
        posted_at=_parse_posted_at(item),
    )


class JSearchProvider:
    """RapidAPI JSearch implementation of the `JobSearchProvider` protocol."""

    source_name: str = "jsearch"

    def __init__(
        self,
        api_key: str | SecretStr | None,
        *,
        host: str = DEFAULT_JSEARCH_HOST,
        client: httpx.AsyncClient | None = None,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
        sleep_func: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        raw_key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        self._api_key = raw_key.strip() if isinstance(raw_key, str) else ""
        self._host = host.strip() or DEFAULT_JSEARCH_HOST
        self._client = client
        self._timeout = timeout
        self._max_retries = max(0, max_retries)
        self._backoff_base_seconds = max(0.0, backoff_base_seconds)
        self._sleep = sleep_func

    def _build_query_params(self, filters: SearchFilters) -> dict[str, str]:
        """Translate canonical `SearchFilters` into JSearch `/search` query parameters."""
        query_text = f"{filters.query} in {filters.location}" if filters.location else filters.query
        params: dict[str, str] = {
            "query": query_text,
            "page": str(filters.page),
            "num_pages": str(filters.num_pages),
            "country": filters.country,
            "date_posted": filters.date_posted,
        }
        if filters.remote_only:
            params["work_from_home"] = "true"
        if filters.employment_types:
            params["employment_types"] = ",".join(filters.employment_types)
        return params

    async def search(self, filters: SearchFilters) -> list[JobRecord]:
        """Query JSearch `/search` and return normalized `JobRecord` listings."""
        if not self._api_key:
            raise ProviderAuthError(
                "RAPIDAPI_KEY is not configured. Set RAPIDAPI_KEY in your .env file "
                "or Claude Desktop MCP environment configuration."
            )

        url = f"https://{self._host}{DEFAULT_SEARCH_PATH}"
        headers = {
            "x-rapidapi-key": self._api_key,
            "x-rapidapi-host": self._host,
        }
        params = self._build_query_params(filters)

        if self._client is not None:
            response = await self._request_with_retries(
                self._client, url=url, headers=headers, params=params
            )
        else:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await self._request_with_retries(
                    client, url=url, headers=headers, params=params
                )

        return self._parse_response(response)

    async def _request_with_retries(
        self,
        client: httpx.AsyncClient,
        *,
        url: str,
        headers: dict[str, str],
        params: dict[str, str],
    ) -> httpx.Response:
        """Send a GET request with exponential backoff retries on network/timeout/5xx errors."""
        total_attempts = self._max_retries + 1

        for attempt in range(total_attempts):
            try:
                response = await client.get(
                    url,
                    headers=headers,
                    params=params,
                    timeout=self._timeout,
                )
            except httpx.TimeoutException as exc:
                if attempt < self._max_retries:
                    delay = self._backoff_base_seconds * (2**attempt)
                    logger.warning(
                        "JSearch request timed out (attempt %d/%d); retrying in %.1fs",
                        attempt + 1,
                        total_attempts,
                        delay,
                    )
                    await self._sleep(delay)
                    continue
                raise ProviderUnavailableError(
                    "JSearch request timed out after retries. Please try again shortly."
                ) from exc
            except httpx.TransportError as exc:
                if attempt < self._max_retries:
                    delay = self._backoff_base_seconds * (2**attempt)
                    logger.warning(
                        "JSearch network error (attempt %d/%d): %s; retrying in %.1fs",
                        attempt + 1,
                        total_attempts,
                        type(exc).__name__,
                        delay,
                    )
                    await self._sleep(delay)
                    continue
                raise ProviderUnavailableError(
                    f"Could not reach JSearch after retries ({type(exc).__name__}). "
                    "Check your internet connection and try again."
                ) from exc

            status = response.status_code

            if 200 <= status < 300:
                return response

            # Never retry 4xx client/auth/quota errors; surface actionable guidance immediately.
            if status in (401, 403):
                raise ProviderAuthError(
                    f"JSearch authentication failed (HTTP {status}). Verify that RAPIDAPI_KEY "
                    "is valid and subscribed to JSearch on RapidAPI.",
                    status_code=status,
                )

            if status == 429:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                raise ProviderRateLimitError(
                    "JSearch rate limit or RapidAPI quota exceeded (HTTP 429). "
                    "Wait briefly or check your RapidAPI plan quota before retrying.",
                    status_code=status,
                    retry_after=retry_after,
                )

            if 400 <= status < 500:
                detail = _extract_error_message(response)
                detail_suffix = f" Details: {detail}" if detail else ""
                raise ProviderError(
                    f"JSearch rejected the search request (HTTP {status}). "
                    f"Check your query parameters and try again.{detail_suffix}",
                    status_code=status,
                )

            # Retry transient 5xx server failures up to `max_retries`.
            if status >= 500:
                if attempt < self._max_retries:
                    delay = self._backoff_base_seconds * (2**attempt)
                    logger.warning(
                        "JSearch returned HTTP %d (attempt %d/%d); retrying in %.1fs",
                        status,
                        attempt + 1,
                        total_attempts,
                        delay,
                    )
                    await self._sleep(delay)
                    continue
                raise ProviderUnavailableError(
                    f"JSearch service is temporarily unavailable (HTTP {status}) after retries. "
                    "Please try again later.",
                    status_code=status,
                )

            raise ProviderUnavailableError(
                f"JSearch returned an unexpected HTTP status ({status}).",
                status_code=status,
            )

        # Unreachable because the loop always returns or raises on the final attempt.
        raise ProviderUnavailableError("JSearch request failed unexpectedly.")

    def _parse_response(self, response: httpx.Response) -> list[JobRecord]:
        """Parse and normalize the JSON body from a successful JSearch response."""
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderUnavailableError(
                "JSearch returned a malformed JSON response."
            ) from exc

        if not isinstance(payload, dict):
            raise ProviderUnavailableError(
                "JSearch returned an unexpected response structure."
            )

        raw_data = payload.get("data")
        if raw_data is None:
            return []

        # JSearch `/search-v2` returns `data: {"jobs": [...], "cursor": ...}`,
        # while legacy `/search` returned `data: [...]`. Support both shapes.
        if isinstance(raw_data, dict):
            raw_jobs = raw_data.get("jobs")
            if raw_jobs is None:
                return []
        else:
            raw_jobs = raw_data

        if not isinstance(raw_jobs, list):
            raise ProviderUnavailableError(
                "JSearch returned an unexpected non-list jobs payload in its response."
            )

        records: list[JobRecord] = []
        for idx, item in enumerate(raw_jobs):
            if not isinstance(item, dict):
                logger.warning("Skipping non-object JSearch result at index %d", idx)
                continue
            records.append(normalize_jsearch_item(item, source=self.source_name))

        return records
