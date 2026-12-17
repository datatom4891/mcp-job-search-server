"""Unit tests for the RapidAPI JSearch provider using `respx` HTTP mocks."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
import respx
from pydantic import SecretStr

from job_search_server.schemas import SearchFilters
from job_search_server.services.providers.base import (
    JobSearchProvider,
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)
from job_search_server.services.providers.jsearch import JSearchProvider

SEARCH_URL = "https://jsearch.p.rapidapi.com/search-v2"


def _make_sleep_recorder() -> tuple[list[float], object]:
    """Return a list recording sleep durations and an async no-op sleep coroutine."""
    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    return delays, fake_sleep


@respx.mock
async def test_jsearch_headers_query_params_and_normalization() -> None:
    """Verify RapidAPI headers, query parameter mapping, and canonical `JobRecord` normalization."""
    route = respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "OK",
                "data": [
                    {
                        "job_id": "jsearch-101",
                        "job_title": "Senior Python Engineer",
                        "employer_name": "Acme Cloud",
                        "job_location": "Austin, TX",
                        "job_is_remote": True,
                        "job_employment_type": "FULLTIME",
                        "job_min_salary": 150000,
                        "job_max_salary": 185000,
                        "job_salary_currency": "USD",
                        "job_salary_period": "YEAR",
                        "job_description": "  Build async Python MCP servers and APIs.  ",
                        "job_apply_link": "https://acme.example/jobs/101",
                        "job_publisher": "LinkedIn",
                        "job_posted_at_datetime_utc": "2026-11-30T15:30:00.000Z",
                    },
                    {
                        # Exercise fallbacks: city/state/country, employment_types list,
                        # apply_options URL, epoch timestamp, and missing salary.
                        "job_id": "jsearch-102",
                        "job_title": "Backend Engineer",
                        "employer_name": "Beta Labs",
                        "job_city": "Seattle",
                        "job_state": "WA",
                        "job_country": "US",
                        "job_is_remote": False,
                        "job_employment_types": ["CONTRACTOR"],
                        "job_description": "Maintain distributed services.",
                        "apply_options": [
                            {"publisher": "Indeed", "apply_link": "https://indeed.example/102"}
                        ],
                        "job_publisher": "Indeed",
                        "job_posted_at_timestamp": 1764500000,
                    },
                    "skip-malformed-non-dict-entry",
                ],
            },
        )
    )

    provider = JSearchProvider(SecretStr("test-rapidapi-key"))
    assert isinstance(provider, JobSearchProvider)

    filters = SearchFilters(
        query="Python Engineer",
        location="Austin, TX",
        country="us",
        date_posted="week",
        remote_only=True,
        employment_types=["FULLTIME", "CONTRACTOR"],
        page=2,
        num_pages=2,
    )
    jobs = await provider.search(filters)

    assert route.called
    request = route.calls[0].request
    assert request.headers["x-rapidapi-key"] == "test-rapidapi-key"
    assert request.headers["x-rapidapi-host"] == "jsearch.p.rapidapi.com"
    assert request.url.params["query"] == "Python Engineer in Austin, TX"
    assert request.url.params["page"] == "2"
    assert request.url.params["num_pages"] == "2"
    assert request.url.params["country"] == "us"
    assert request.url.params["date_posted"] == "week"
    assert request.url.params["work_from_home"] == "true"
    assert request.url.params["employment_types"] == "FULLTIME,CONTRACTOR"

    assert len(jobs) == 2

    first = jobs[0]
    assert first.source == "jsearch"
    assert first.external_id == "jsearch-101"
    assert first.title == "Senior Python Engineer"
    assert first.company == "Acme Cloud"
    assert first.location == "Austin, TX"
    assert first.is_remote is True
    assert first.employment_type == "FULLTIME"
    assert first.salary_min == 150000.0
    assert first.salary_max == 185000.0
    assert first.salary_currency == "USD"
    assert first.salary_period == "YEAR"
    assert first.description == "Build async Python MCP servers and APIs."
    assert first.apply_url == "https://acme.example/jobs/101"
    assert first.publisher == "LinkedIn"
    assert first.posted_at == datetime(2026, 11, 30, 15, 30, tzinfo=UTC)

    second = jobs[1]
    assert second.external_id == "jsearch-102"
    assert second.location == "Seattle, WA, US"
    assert second.is_remote is False
    assert second.employment_type == "CONTRACTOR"
    assert second.salary_min is None
    assert second.salary_max is None
    assert second.apply_url == "https://indeed.example/102"
    assert second.posted_at == datetime.fromtimestamp(1764500000, tz=UTC)


@respx.mock
async def test_jsearch_omits_optional_params_when_unset() -> None:
    """Ensure `work_from_home` and `employment_types` are omitted when not enabled."""
    route = respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(200, json={"status": "OK", "data": []})
    )

    provider = JSearchProvider("test-key")
    jobs = await provider.search(SearchFilters(query="Data Engineer"))

    assert jobs == []
    params = route.calls[0].request.url.params
    assert params["query"] == "Data Engineer"
    assert "work_from_home" not in params
    assert "employment_types" not in params


@respx.mock
async def test_jsearch_retries_on_5xx_with_exponential_backoff_and_succeeds() -> None:
    """Verify HTTP 500/503 responses retry up to 2 times with 1s and 2s backoff."""
    delays, fake_sleep = _make_sleep_recorder()
    route = respx.get(SEARCH_URL).mock(
        side_effect=[
            httpx.Response(500, json={"message": "Internal error"}),
            httpx.Response(503, json={"message": "Service unavailable"}),
            httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "job_id": "recovered-1",
                            "job_title": "ML Engineer",
                            "employer_name": "Recovery Corp",
                            "job_description": "Train models.",
                        }
                    ]
                },
            ),
        ]
    )

    provider = JSearchProvider("test-key", sleep_func=fake_sleep)
    jobs = await provider.search(SearchFilters(query="ML Engineer"))

    assert route.call_count == 3
    assert delays == [1.0, 2.0]
    assert len(jobs) == 1
    assert jobs[0].external_id == "recovered-1"


@respx.mock
async def test_jsearch_retries_on_timeout_and_succeeds() -> None:
    """Verify transient read timeouts trigger retry and succeed when the next attempt works."""
    delays, fake_sleep = _make_sleep_recorder()
    route = respx.get(SEARCH_URL).mock(
        side_effect=[
            httpx.ReadTimeout("timed out"),
            httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "job_id": "after-timeout-1",
                            "job_title": "Platform Engineer",
                            "employer_name": "Cloud Co",
                            "job_description": "Run Kubernetes.",
                        }
                    ]
                },
            ),
        ]
    )

    provider = JSearchProvider("test-key", sleep_func=fake_sleep)
    jobs = await provider.search(SearchFilters(query="Platform Engineer"))

    assert route.call_count == 2
    assert delays == [1.0]
    assert jobs[0].external_id == "after-timeout-1"


@respx.mock
async def test_jsearch_raises_unavailable_after_exhausting_retries() -> None:
    """Verify persistent network errors raise `ProviderUnavailableError` after max retries."""
    delays, fake_sleep = _make_sleep_recorder()
    route = respx.get(SEARCH_URL).mock(side_effect=httpx.ConnectError("DNS failed"))

    provider = JSearchProvider("test-key", sleep_func=fake_sleep)
    with pytest.raises(ProviderUnavailableError, match="Could not reach JSearch"):
        await provider.search(SearchFilters(query="Python"))

    assert route.call_count == 3
    assert delays == [1.0, 2.0]


@respx.mock
@pytest.mark.parametrize("status_code", [401, 403])
async def test_jsearch_auth_errors_do_not_retry(status_code: int) -> None:
    """Verify 401/403 map to `ProviderAuthError` immediately without retrying."""
    delays, fake_sleep = _make_sleep_recorder()
    route = respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(status_code, json={"message": "Unauthorized"})
    )

    provider = JSearchProvider("bad-key", sleep_func=fake_sleep)
    with pytest.raises(ProviderAuthError, match=str(status_code)) as exc_info:
        await provider.search(SearchFilters(query="Python"))

    assert exc_info.value.status_code == status_code
    assert route.call_count == 1
    assert delays == []


@respx.mock
async def test_jsearch_rate_limit_does_not_retry_and_parses_retry_after() -> None:
    """Verify HTTP 429 raises `ProviderRateLimitError` immediately with `retry_after`."""
    delays, fake_sleep = _make_sleep_recorder()
    route = respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(
            429,
            headers={"Retry-After": "45"},
            json={"message": "Too many requests"},
        )
    )

    provider = JSearchProvider("test-key", sleep_func=fake_sleep)
    with pytest.raises(ProviderRateLimitError, match="429") as exc_info:
        await provider.search(SearchFilters(query="Python"))

    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after == 45.0
    assert route.call_count == 1
    assert delays == []


@respx.mock
async def test_jsearch_other_4xx_does_not_retry() -> None:
    """Verify non-auth 4xx responses (e.g., 400) fail immediately with `ProviderError`."""
    delays, fake_sleep = _make_sleep_recorder()
    route = respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(400, json={"message": "Bad query"})
    )

    provider = JSearchProvider("test-key", sleep_func=fake_sleep)
    with pytest.raises(ProviderError, match="400") as exc_info:
        await provider.search(SearchFilters(query="Python"))

    assert not isinstance(exc_info.value, ProviderUnavailableError)
    assert exc_info.value.status_code == 400
    assert "Bad query" in str(exc_info.value)
    assert route.call_count == 1
    assert delays == []


@respx.mock
async def test_jsearch_parses_v2_nested_jobs_payload() -> None:
    """Verify JSearch `/search-v2` `data.jobs` envelope is parsed and prefers stable `job_uid`."""
    respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "OK",
                "data": {
                    "jobs": [
                        {
                            "job_id": "volatile-session-token-12345",
                            "job_uid": "i6fqHqt3Yxr4lN6zAAAAAA==",
                            "job_title": "Python Developer",
                            "employer_name": "Aktra",
                            "job_location": "McLean, VA",
                            "job_is_remote": False,
                            "job_employment_type": "Full-time",
                            "job_description": "Seeking a Python Developer.",
                            "job_apply_link": "https://example.com/v2-job-1",
                            "job_publisher": "Indeed",
                        },
                        {
                            "job_id": "fallback-job-id-only",
                            "job_title": "Backend Engineer",
                            "employer_name": "Beta",
                            "job_description": "No job_uid present.",
                        },
                    ],
                    "cursor": "next-page-token",
                },
            },
        )
    )

    provider = JSearchProvider("test-key")
    jobs = await provider.search(SearchFilters(query="Python Developer"))

    assert len(jobs) == 2
    assert jobs[0].external_id == "i6fqHqt3Yxr4lN6zAAAAAA=="
    assert jobs[0].title == "Python Developer"
    assert jobs[0].company == "Aktra"
    assert jobs[1].external_id == "fallback-job-id-only"


@respx.mock
async def test_jsearch_missing_api_key_fails_before_http_request() -> None:
    """Verify missing or blank API keys raise `ProviderAuthError` without making a request."""
    route = respx.get(SEARCH_URL).mock(return_value=httpx.Response(200, json={"data": []}))

    provider = JSearchProvider(None)
    with pytest.raises(ProviderAuthError, match="RAPIDAPI_KEY"):
        await provider.search(SearchFilters(query="Python"))

    assert not route.called


@respx.mock
async def test_jsearch_malformed_json_raises_unavailable() -> None:
    """Verify invalid JSON bodies raise `ProviderUnavailableError` cleanly."""
    respx.get(SEARCH_URL).mock(return_value=httpx.Response(200, text="<html>error</html>"))

    provider = JSearchProvider("test-key")
    with pytest.raises(ProviderUnavailableError, match="malformed JSON"):
        await provider.search(SearchFilters(query="Python"))
