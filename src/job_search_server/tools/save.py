"""MCP tool registration for `save_jobs`."""

import logging
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from job_search_server.db.repository import JobRepository
from job_search_server.schemas import SaveJobsResult
from job_search_server.services.search_cache import SearchCache

logger = logging.getLogger(__name__)


def _resolve_save_deps(
    ctx: Context[Any, Any],
    cache: SearchCache | None,
    repository: JobRepository | None,
) -> tuple[SearchCache, JobRepository]:
    """Return explicitly injected dependencies or pull them from MCP lifespan context."""
    if cache is not None and repository is not None:
        return cache, repository

    lifespan_ctx = ctx.request_context.lifespan_context
    resolved_cache = cache if cache is not None else lifespan_ctx.search_cache
    resolved_repo = repository if repository is not None else lifespan_ctx.repository
    return resolved_cache, resolved_repo


def register_save_tools(
    mcp: MCPServer[Any],
    *,
    cache: SearchCache | None = None,
    repository: JobRepository | None = None,
) -> None:
    """Register the `save_jobs` tool on `mcp`.

    Persists full job descriptions and search metadata from the ephemeral `SearchCache`
    into a new SQLite `SearchSession`, deduplicating jobs via `JobRepository`.
    """

    @mcp.tool(
        name="save_jobs",
        description=(
            "Persist user-selected jobs from a recent `search_jobs` call into the local SQLite "
            "database as a saved search session. Pass the `search_id` and list of `external_id` "
            "values returned by `search_jobs`."
        ),
    )
    async def save_jobs(
        search_id: Annotated[
            str,
            Field(description="Temporary `search_id` returned by a recent `search_jobs` call."),
        ],
        job_ids: Annotated[
            list[str],
            Field(description="Non-empty list of job `external_id` values to save from that search."),
        ],
        ctx: Context[Any, Any],
        notes: Annotated[
            str | None,
            Field(description="Optional user notes to attach to the saved search session."),
        ] = None,
    ) -> SaveJobsResult:
        cleaned_search_id = search_id.strip()
        if not cleaned_search_id:
            raise ToolError("`search_id` must not be blank. Run `search_jobs` first to obtain one.")

        cleaned_job_ids = [item.strip() for item in job_ids if isinstance(item, str) and item.strip()]
        if not cleaned_job_ids:
            raise ToolError(
                "`job_ids` must contain at least one job `external_id` from `search_jobs`."
            )

        active_cache, active_repo = _resolve_save_deps(ctx, cache, repository)
        lookup = active_cache.select_jobs(cleaned_search_id, cleaned_job_ids)

        if lookup is None:
            raise ToolError(
                f"Search results for `search_id` '{cleaned_search_id}' were not found or have "
                "expired from the in-memory cache. Please run `search_jobs` again before saving."
            )

        if not lookup.matched_jobs:
            available = list(lookup.entry.jobs_by_id.keys())
            sample = ", ".join(available[:5]) if available else "(none)"
            raise ToolError(
                f"None of the requested `job_ids` ({', '.join(lookup.unknown_job_ids)}) matched "
                f"cached results for '{cleaned_search_id}'. Available IDs include: {sample}."
            )

        cleaned_notes = notes.strip() if isinstance(notes, str) and notes.strip() else None

        result = await active_repo.save_search_session(
            filters=lookup.entry.filters,
            source=lookup.entry.source,
            jobs=lookup.matched_jobs,
            notes=cleaned_notes,
            unknown_job_ids=lookup.unknown_job_ids,
        )
        logger.info(
            "Saved %d jobs (created=%d, updated=%d) in session %d",
            result.saved_count,
            result.created_jobs_count,
            result.updated_jobs_count,
            result.session_id,
        )
        return result
