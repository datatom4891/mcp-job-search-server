"""Read-only MCP tool registrations for saved search sessions and jobs in SQLite."""

import logging
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from job_search_server.db.repository import JobRepository
from job_search_server.schemas import (
    JobRecord,
    JobSummary,
    SearchSessionDetail,
    SearchSessionSummary,
)

logger = logging.getLogger(__name__)

_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


class SearchSessionListResponse(BaseModel):
    """Structured response returned by the `list_sessions` MCP tool."""

    count: int = Field(ge=0)
    sessions: list[SearchSessionSummary] = Field(default_factory=list)


class SavedJobListResponse(BaseModel):
    """Structured response returned by the `list_saved_jobs` MCP tool."""

    count: int = Field(ge=0)
    jobs: list[JobSummary] = Field(default_factory=list)


def _resolve_repository(
    ctx: Context[Any, Any],
    repository: JobRepository | None,
) -> JobRepository:
    """Return an explicitly injected `JobRepository` or pull it from MCP lifespan context."""
    if repository is not None:
        return repository
    return ctx.request_context.lifespan_context.repository


def register_job_tools(
    mcp: MCPServer[Any],
    *,
    repository: JobRepository | None = None,
) -> None:
    """Register read-only `list_sessions`, `get_session`, `list_saved_jobs`, and `get_saved_job`."""

    @mcp.tool(
        name="list_sessions",
        title="List Saved Search Sessions",
        description=(
            "List all saved job search sessions in the local SQLite database ordered newest-first "
            "with query, location, filters, notes, timestamp, and saved job count."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def list_sessions(ctx: Context[Any, Any]) -> SearchSessionListResponse:
        repo = _resolve_repository(ctx, repository)
        sessions = await repo.list_sessions()
        return SearchSessionListResponse(count=len(sessions), sessions=sessions)

    @mcp.tool(
        name="get_session",
        title="Get Saved Search Session",
        description=(
            "Fetch a saved search session by numeric `session_id` or `'latest'`. Returns concise "
            "job summaries (~300-char snippets) by default; set `include_full_descriptions=true` "
            "when complete unclipped job descriptions are needed."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def get_session(
        session_id: Annotated[
            int | str,
            Field(description="Numeric saved search session ID (e.g., `1`) or `'latest'`."),
        ],
        ctx: Context[Any, Any],
        include_full_descriptions: Annotated[
            bool,
            Field(
                description=(
                    "Set true to return full unclipped job descriptions instead of ~300-char "
                    "summaries (default: false)."
                )
            ),
        ] = False,
    ) -> SearchSessionDetail:
        repo = _resolve_repository(ctx, repository)

        if isinstance(session_id, bool):
            raise ToolError(
                "Invalid `session_id`: expected a positive integer (e.g., `1`) or `'latest'`."
            )

        if isinstance(session_id, str):
            cleaned = session_id.strip()
            if cleaned.lower() == "latest":
                latest_id = await repo.get_latest_session_id()
                if latest_id is None:
                    raise ToolError(
                        "No saved search sessions exist in the database yet. "
                        "Run `search_jobs` and `save_jobs` first."
                    )
                target_id = latest_id
            else:
                try:
                    target_id = int(cleaned)
                except ValueError as exc:
                    raise ToolError(
                        f"Invalid `session_id` '{session_id}': expected a positive integer "
                        "(e.g., `1`) or `'latest'`."
                    ) from exc
        else:
            target_id = session_id

        if target_id < 1:
            raise ToolError(
                f"Invalid `session_id` '{session_id}': expected a positive integer >= 1 or `'latest'`."
            )

        detail = await repo.get_session(
            target_id,
            include_full_descriptions=include_full_descriptions,
        )
        if detail is None:
            raise ToolError(
                f"Search session {target_id} was not found. Call `list_sessions` to see "
                "available saved sessions."
            )
        return detail

    @mcp.tool(
        name="list_saved_jobs",
        title="List Saved Jobs (Summaries)",
        description=(
            "List unique saved jobs across all sessions ordered newest-first as concise summaries "
            "(with ~300-char snippets). Call `get_saved_job` with a job's DB `id` for its full "
            "description and associated `session_ids`."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def list_saved_jobs(
        ctx: Context[Any, Any],
        limit: Annotated[
            int,
            Field(ge=1, le=100, description="Maximum number of saved jobs to return (1-100, default: 50)."),
        ] = 50,
    ) -> SavedJobListResponse:
        repo = _resolve_repository(ctx, repository)
        jobs = await repo.list_saved_jobs(limit=limit)
        return SavedJobListResponse(count=len(jobs), jobs=jobs)

    @mcp.tool(
        name="get_saved_job",
        title="Get Saved Job Detail",
        description=(
            "Fetch complete details for a single saved job by its local database `job_id`, "
            "including the full unclipped description, salary, publisher, apply URL, and all "
            "associated `session_ids`."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def get_saved_job(
        job_id: Annotated[
            int,
            Field(ge=1, description="Local SQLite database `id` of the saved job (e.g., `1`)."),
        ],
        ctx: Context[Any, Any],
    ) -> JobRecord:
        repo = _resolve_repository(ctx, repository)
        job = await repo.get_job(job_id)
        if job is None:
            raise ToolError(
                f"Saved job {job_id} was not found. Call `list_saved_jobs` to see available saved jobs."
            )
        return job
