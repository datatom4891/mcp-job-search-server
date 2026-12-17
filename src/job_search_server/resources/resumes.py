"""MCP resource registrations for local PDF resumes (`resumes://`)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ResourceNotFoundError

from job_search_server.services.resumes import (
    InvalidResumeFilenameError,
    ResumeDirectoryNotFoundError,
    ResumeError,
    ResumeNotFoundError,
    ResumeParseError,
    ResumeService,
)

logger = logging.getLogger(__name__)

ResumeServiceProvider = ResumeService | Callable[[], ResumeService]


def _resolve_resume_service(
    resume_service: ResumeServiceProvider | None,
    ctx: Context[Any, Any] | None = None,
) -> ResumeService:
    """Return an explicitly injected `ResumeService`, call a provider, or read lifespan context."""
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
    raise ResourceError("ResumeService is not configured on this server.")


def register_resume_resources(
    mcp: MCPServer[Any],
    *,
    resume_service: ResumeServiceProvider | None = None,
) -> None:
    """Register `resumes://list` and `resumes://{filename}` resources on `mcp`.

    Static resources in `MCPServer` do not receive a `Context` parameter, so callers
    should pass either a `ResumeService` instance or a zero-argument callable returning
    the active service (e.g., backed by the server lifespan context).
    """

    @mcp.resource(
        "resumes://list",
        name="list_resumes",
        title="Available PDF Resumes",
        description=(
            "List available local `.pdf` resume files in `RESUME_DIR` with filename, "
            "last_modified timestamp, size_bytes, and `resumes://{filename}` URI."
        ),
        mime_type="application/json",
    )
    async def list_resumes_resource() -> str:
        service = _resolve_resume_service(resume_service)
        try:
            items = await asyncio.to_thread(service.list_resumes)
        except ResumeDirectoryNotFoundError as exc:
            logger.warning("Resume directory unavailable: %s", exc)
            raise ResourceError(str(exc)) from exc
        except ResumeError as exc:
            logger.warning("Failed to list resumes: %s", exc)
            raise ResourceError(str(exc)) from exc

        payload = {
            "count": len(items),
            "resumes": [item.model_dump(mode="json") for item in items],
        }
        return json.dumps(payload, indent=2)

    @mcp.resource(
        "resumes://{filename}",
        name="read_resume",
        title="Resume Markdown Content",
        description=(
            "Read a single local PDF resume from `RESUME_DIR` converted into structured "
            "Markdown (cached in memory by filename and modification time)."
        ),
        mime_type="text/markdown",
    )
    async def read_resume_resource(filename: str, ctx: Context[Any, Any]) -> str:
        service = _resolve_resume_service(resume_service, ctx)
        try:
            return await service.read_resume(filename)
        except ResumeNotFoundError as exc:
            logger.info("Requested resume not found: %s", filename)
            raise ResourceNotFoundError(
                f"{exc} Read `resumes://list` to see available resume filenames."
            ) from exc
        except (
            InvalidResumeFilenameError,
            ResumeDirectoryNotFoundError,
            ResumeParseError,
            ResumeError,
        ) as exc:
            logger.warning("Failed to read resume '%s': %s", filename, exc)
            raise ResourceError(str(exc)) from exc
