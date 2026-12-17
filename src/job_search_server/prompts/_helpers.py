"""Shared dependency-resolution, validation, and data-embedding helpers for MCP prompts."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context

from job_search_server.db.repository import JobRepository
from job_search_server.schemas import SearchSessionDetail, SearchSessionSummary
from job_search_server.services.resumes import ResumeError, ResumeService

RepositoryProvider = JobRepository | Callable[[], JobRepository]
ResumeServiceProvider = ResumeService | Callable[[], ResumeService]


def resolve_repository(
    repository: RepositoryProvider | None,
    ctx: Context[Any, Any] | None = None,
) -> JobRepository:
    """Return an injected `JobRepository`, call a provider, or read from lifespan context."""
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
    raise RuntimeError("JobRepository is not configured on this server.")


def resolve_resume_service(
    resume_service: ResumeServiceProvider | None,
    ctx: Context[Any, Any] | None = None,
) -> ResumeService:
    """Return an injected `ResumeService`, call a provider, or read from lifespan context."""
    if callable(resume_service):
        return resume_service()
    if resume_service is not None:
        return resume_service
    if ctx is not None:
        try:
            lifespan_ctx = ctx.request_context.lifespan_context
            service = getattr(lifespan_ctx, "resume_service", None)
            if service is not None:
                return service
        except ValueError:
            pass
    raise RuntimeError("ResumeService is not configured on this server.")


def clean_optional_str(value: str | None) -> str | None:
    """Strip whitespace and treat empty strings from MCP prompt UIs as `None`."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def parse_bool_flag(value: bool | str | None) -> bool | None:
    """Parse an optional boolean or string flag (`true`/`false`/`yes`/`no`/`1`/`0`)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if cleaned in {"true", "1", "yes", "y", "on"}:
        return True
    if cleaned in {"false", "0", "no", "n", "off"}:
        return False
    return None


def parse_positive_int(raw: str | int, *, field_name: str) -> tuple[int | None, str | None]:
    """Parse a positive integer argument, returning `(value, error_message)`."""
    if isinstance(raw, bool):
        return None, f"Invalid `{field_name}` '{raw}': expected a positive integer."
    if isinstance(raw, int):
        if raw >= 1:
            return raw, None
        return None, f"Invalid `{field_name}` '{raw}': expected a positive integer >= 1."

    cleaned = raw.strip()
    try:
        parsed = int(cleaned)
    except ValueError:
        return None, f"Invalid `{field_name}` '{raw}': expected a positive integer."
    if parsed < 1:
        return None, f"Invalid `{field_name}` '{raw}': expected a positive integer >= 1."
    return parsed, None


def parse_top_n(raw: str | int | None, *, default: int = 5) -> int:
    """Parse `top_n` prompt argument with safe bounds and fallback to `default`."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    parsed, _ = parse_positive_int(raw, field_name="top_n")
    if parsed is None:
        return default
    return min(parsed, 25)


async def resolve_session_detail(
    repo: JobRepository,
    raw_session_id: str,
    *,
    include_full_descriptions: bool = True,
) -> tuple[SearchSessionDetail | None, str | None]:
    """Resolve `session_id` (including `'latest'`) into a `SearchSessionDetail` or error string."""
    cleaned = raw_session_id.strip()
    if cleaned.lower() == "latest":
        latest_id = await repo.get_latest_session_id()
        if latest_id is None:
            return (
                None,
                (
                    "Requested `session_id='latest'`, but no saved search sessions exist in the "
                    "database yet. Run `search_jobs` and `save_jobs` first to create a session."
                ),
            )
        target_id = latest_id
    else:
        parsed_id, parse_err = parse_positive_int(cleaned, field_name="session_id")
        if parse_err is not None or parsed_id is None:
            return (
                None,
                f"{parse_err} Pass a numeric session ID from `jobs://sessions` or `'latest'`.",
            )
        target_id = parsed_id

    detail = await repo.get_session(
        target_id,
        include_full_descriptions=include_full_descriptions,
    )
    if detail is None:
        return (
            None,
            f"Saved search session `{target_id}` was not found in the database.",
        )
    return detail, None


def format_sessions_list_json(sessions: list[SearchSessionSummary]) -> str:
    """Serialize lightweight session summaries matching the `jobs://sessions` resource."""
    payload = {
        "count": len(sessions),
        "sessions": [session.model_dump(mode="json") for session in sessions],
    }
    return json.dumps(payload, indent=2)


async def load_resume_markdown(
    resume_service: ResumeService,
    resume_filename: str,
) -> tuple[str | None, str | None]:
    """Read resume Markdown or return a graceful user-facing error message."""
    cleaned = resume_filename.strip()
    if not cleaned:
        return None, "A `resume_filename` is required (e.g., `my_resume.pdf`)."
    try:
        markdown = await resume_service.read_resume(cleaned)
    except ResumeError as exc:
        return None, str(exc)
    return markdown, None


async def format_available_resumes_json(resume_service: ResumeService) -> str:
    """Return JSON listing available PDFs for error guidance, or a fallback error payload."""
    try:
        items = await asyncio.to_thread(resume_service.list_resumes)
    except ResumeError as exc:
        return json.dumps({"count": 0, "resumes": [], "error": str(exc)}, indent=2)

    payload = {
        "count": len(items),
        "resumes": [item.model_dump(mode="json") for item in items],
    }
    return json.dumps(payload, indent=2)
