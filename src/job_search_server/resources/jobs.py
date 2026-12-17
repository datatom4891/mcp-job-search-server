"""MCP resource registrations for saved search sessions and jobs (`jobs://`)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ResourceNotFoundError

from job_search_server.db.repository import JobRepository

logger = logging.getLogger(__name__)

RepositoryProvider = JobRepository | Callable[[], JobRepository]


def _resolve_repository(
    repository: RepositoryProvider | None,
    ctx: Context[Any, Any] | None = None,
) -> JobRepository:
    """Return an explicitly injected `JobRepository`, call a provider, or read lifespan context."""
    if callable(repository):
        return repository()
    if repository is not None:
        return repository
    if ctx is not None:
        try:
            lifespan_ctx = ctx.request_context.lifespan_context
            repo = getattr(lifespan_ctx, "repository", None)
            if repo is not None:
                return repo
        except ValueError:
            pass
    raise ResourceError("JobRepository is not configured on this server.")


def _parse_positive_int(raw: str, *, field_name: str, example_uri: str) -> int:
    """Parse a URI template identifier as a positive integer or raise `ResourceError`."""
    cleaned = raw.strip()
    try:
        value = int(cleaned)
    except ValueError as exc:
        raise ResourceError(
            f"Invalid {field_name} '{raw}': expected a positive integer (e.g., `{example_uri}`)."
        ) from exc

    if value < 1:
        raise ResourceError(
            f"Invalid {field_name} '{raw}': expected a positive integer >= 1 (e.g., `{example_uri}`)."
        )
    return value


def register_job_resources(
    mcp: MCPServer[Any],
    *,
    repository: RepositoryProvider | None = None,
) -> None:
    """Register all five `jobs://` resources and templates on `mcp`.

    Static resources (`jobs://sessions`, `jobs://saved`) do not receive a `Context`
    parameter in `MCPServer`, so callers should pass either a `JobRepository` instance
    or a zero-argument callable returning the active repository.
    """

    @mcp.resource(
        "jobs://sessions",
        name="list_search_sessions",
        title="Saved Job Search Sessions",
        description=(
            "List all saved job search sessions ordered newest-first with query, location, "
            "filters, notes, timestamp, and saved job count."
        ),
        mime_type="application/json",
    )
    async def list_sessions_resource() -> str:
        repo = _resolve_repository(repository)
        sessions = await repo.list_sessions()
        payload = {
            "count": len(sessions),
            "sessions": [session.model_dump(mode="json") for session in sessions],
        }
        return json.dumps(payload, indent=2)

    @mcp.resource(
        "jobs://sessions/{session_id}",
        name="get_search_session",
        title="Saved Search Session (Summaries)",
        description=(
            "Return metadata and concise job summaries (with ~300-char snippets) for a single "
            "saved search session."
        ),
        mime_type="application/json",
    )
    async def get_session_resource(session_id: str, ctx: Context[Any, Any]) -> str:
        parsed_id = _parse_positive_int(
            session_id,
            field_name="session_id",
            example_uri="jobs://sessions/1",
        )
        repo = _resolve_repository(repository, ctx)
        session = await repo.get_session(parsed_id, include_full_descriptions=False)
        if session is None:
            logger.info("Requested search session not found: %d", parsed_id)
            raise ResourceNotFoundError(
                f"Search session {parsed_id} was not found. "
                "Read `jobs://sessions` to list available saved sessions."
            )
        return session.model_dump_json(indent=2)

    @mcp.resource(
        "jobs://sessions/{session_id}/full",
        name="get_search_session_full",
        title="Saved Search Session (Full Descriptions)",
        description=(
            "Return metadata and complete unclipped job descriptions for all jobs in a saved "
            "search session (intended for deep market analysis and matching workflows)."
        ),
        mime_type="application/json",
    )
    async def get_session_full_resource(session_id: str, ctx: Context[Any, Any]) -> str:
        parsed_id = _parse_positive_int(
            session_id,
            field_name="session_id",
            example_uri="jobs://sessions/1/full",
        )
        repo = _resolve_repository(repository, ctx)
        session = await repo.get_session(parsed_id, include_full_descriptions=True)
        if session is None:
            logger.info("Requested full search session not found: %d", parsed_id)
            raise ResourceNotFoundError(
                f"Search session {parsed_id} was not found. "
                "Read `jobs://sessions` to list available saved sessions."
            )
        return session.model_dump_json(indent=2)

    @mcp.resource(
        "jobs://saved",
        name="list_saved_jobs",
        title="All Saved Jobs (Summaries)",
        description=(
            "List unique saved jobs across all search sessions ordered newest-first as concise "
            "job summaries."
        ),
        mime_type="application/json",
    )
    async def list_saved_jobs_resource() -> str:
        repo = _resolve_repository(repository)
        jobs = await repo.list_saved_jobs()
        payload = {
            "count": len(jobs),
            "jobs": [job.model_dump(mode="json") for job in jobs],
        }
        return json.dumps(payload, indent=2)

    @mcp.resource(
        "jobs://saved/{job_id}",
        name="get_saved_job",
        title="Saved Job Detail",
        description=(
            "Return the complete saved job record including full description, salary, publisher, "
            "apply URL, and all associated search session IDs."
        ),
        mime_type="application/json",
    )
    async def get_saved_job_resource(job_id: str, ctx: Context[Any, Any]) -> str:
        parsed_id = _parse_positive_int(
            job_id,
            field_name="job_id",
            example_uri="jobs://saved/1",
        )
        repo = _resolve_repository(repository, ctx)
        job = await repo.get_job(parsed_id)
        if job is None:
            logger.info("Requested saved job not found: %d", parsed_id)
            raise ResourceNotFoundError(
                f"Saved job {parsed_id} was not found. "
                "Read `jobs://saved` to list available saved jobs."
            )
        return job.model_dump_json(indent=2)
