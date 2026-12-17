"""MCP tool registration for `search_jobs`."""

import logging
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field, ValidationError

from job_search_server.schemas import (
    DatePosted,
    EmploymentType,
    SearchFilters,
    SearchJobsResponse,
)
from job_search_server.services.providers.base import (
    JobSearchProvider,
    ProviderError,
    ProviderRateLimitError,
)
from job_search_server.services.search_cache import SearchCache

logger = logging.getLogger(__name__)


def _resolve_search_deps(
    ctx: Context[Any, Any],
    provider: JobSearchProvider | None,
    cache: SearchCache | None,
) -> tuple[JobSearchProvider, SearchCache]:
    """Return explicitly injected dependencies or pull them from MCP lifespan context."""
    if provider is not None and cache is not None:
        return provider, cache

    lifespan_ctx = ctx.request_context.lifespan_context
    resolved_provider = provider if provider is not None else lifespan_ctx.provider
    resolved_cache = cache if cache is not None else lifespan_ctx.search_cache
    return resolved_provider, resolved_cache


def register_search_tools(
    mcp: MCPServer[Any],
    *,
    provider: JobSearchProvider | None = None,
    cache: SearchCache | None = None,
) -> None:
    """Register the `search_jobs` tool on `mcp`.

    In production, dependencies are resolved from the server's lifespan context.
    Passing `provider` and `cache` explicitly simplifies isolated unit/integration tests.
    """

    @mcp.tool(
        name="search_jobs",
        description=(
            "Search for job listings via JSearch and return concise job summaries along with a "
            "temporary `search_id`. Does NOT save results to the database automatically; pass "
            "the `search_id` and chosen `external_id` values to `save_jobs` to persist selected jobs."
        ),
    )
    async def search_jobs(
        query: Annotated[str, Field(description="Role, keywords, or job title to search.")],
        ctx: Context[Any, Any],
        location: Annotated[
            str | None,
            Field(description="Optional city, state, or region (e.g., 'Austin, TX')."),
        ] = None,
        country: Annotated[
            str,
            Field(description="Two-letter ISO country code (default: 'us')."),
        ] = "us",
        date_posted: Annotated[
            DatePosted,
            Field(description="Recency filter: 'all', 'today', '3days', 'week', or 'month'."),
        ] = "all",
        remote_only: Annotated[
            bool,
            Field(description="Set true to restrict results to remote/work-from-home roles."),
        ] = False,
        employment_types: Annotated[
            list[EmploymentType] | None,
            Field(description="Optional list of employment types: FULLTIME, CONTRACTOR, PARTTIME, INTERN."),
        ] = None,
        page: Annotated[
            int,
            Field(ge=1, description="1-based results page number (default: 1)."),
        ] = 1,
        num_pages: Annotated[
            int,
            Field(ge=1, le=3, description="Number of pages to fetch (capped at 1-3)."),
        ] = 1,
    ) -> SearchJobsResponse:
        # Validate and normalize all search inputs through the canonical `SearchFilters` schema.
        try:
            filters = SearchFilters(
                query=query,
                location=location,
                country=country,
                date_posted=date_posted,
                remote_only=remote_only,
                employment_types=employment_types,
                page=page,
                num_pages=num_pages,
            )
        except ValidationError as exc:
            raise ToolError(f"Invalid search parameters: {exc.errors()[0]['msg']}") from exc

        active_provider, active_cache = _resolve_search_deps(ctx, provider, cache)

        try:
            records = await active_provider.search(filters)
        except ProviderRateLimitError as exc:
            logger.warning("Job search rate-limited: %s", exc)
            retry_hint = (
                f" Suggested wait: {int(exc.retry_after)}s."
                if exc.retry_after is not None
                else ""
            )
            raise ToolError(f"{exc}{retry_hint}") from exc
        except ProviderError as exc:
            logger.warning("Job search provider error: %s", exc)
            raise ToolError(str(exc)) from exc

        # Cache full unclipped records in memory; return concise summaries only.
        search_id = active_cache.put(
            filters=filters,
            source=active_provider.source_name,
            jobs=records,
        )
        summaries = [record.to_summary() for record in records]

        return SearchJobsResponse(
            search_id=search_id,
            source=active_provider.source_name,
            query=filters.query,
            location=filters.location,
            filters=filters,
            total_results=len(summaries),
            jobs=summaries,
        )
