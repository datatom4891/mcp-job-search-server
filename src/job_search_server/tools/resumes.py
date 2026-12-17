"""Read-only MCP tool registrations for local PDF resumes (`list_resumes`, `read_resume`)."""

import asyncio
import logging
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from job_search_server.services.resumes import (
    InvalidResumeFilenameError,
    ResumeDirectoryNotFoundError,
    ResumeError,
    ResumeFileInfo,
    ResumeNotFoundError,
    ResumeParseError,
    ResumeService,
)

logger = logging.getLogger(__name__)

_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


class ResumeListResponse(BaseModel):
    """Structured response returned by the `list_resumes` MCP tool."""

    count: int = Field(ge=0)
    resumes: list[ResumeFileInfo] = Field(default_factory=list)


class ResumeContentResponse(BaseModel):
    """Structured Markdown content returned by the `read_resume` MCP tool."""

    filename: str
    uri: str
    markdown: str


def _resolve_resume_service(
    ctx: Context[Any, Any],
    resume_service: ResumeService | None,
) -> ResumeService:
    """Return an explicitly injected `ResumeService` or pull it from MCP lifespan context."""
    if resume_service is not None:
        return resume_service
    return ctx.request_context.lifespan_context.resume_service


def register_resume_tools(
    mcp: MCPServer[Any],
    *,
    resume_service: ResumeService | None = None,
) -> None:
    """Register read-only `list_resumes` and `read_resume` tools on `mcp`."""

    @mcp.tool(
        name="list_resumes",
        title="List Local PDF Resumes",
        description=(
            "List all `.pdf` resume files directly inside the configured local `RESUME_DIR` "
            "with filename, last_modified timestamp, size_bytes, and `resumes://{filename}` URI."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def list_resumes(ctx: Context[Any, Any]) -> ResumeListResponse:
        service = _resolve_resume_service(ctx, resume_service)
        try:
            items = await asyncio.to_thread(service.list_resumes)
        except ResumeDirectoryNotFoundError as exc:
            logger.warning("Resume directory unavailable: %s", exc)
            raise ToolError(str(exc)) from exc
        except ResumeError as exc:
            logger.warning("Failed to list resumes: %s", exc)
            raise ToolError(str(exc)) from exc

        return ResumeListResponse(count=len(items), resumes=items)

    @mcp.tool(
        name="read_resume",
        title="Read Resume as Markdown",
        description=(
            "Read a single local `.pdf` resume from `RESUME_DIR` and return its structured "
            "Markdown content (cached in memory by filename and modification time). Call "
            "`list_resumes` first to discover available filenames."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    async def read_resume(
        filename: Annotated[
            str,
            Field(description="Plain `.pdf` filename inside `RESUME_DIR` (e.g., `my_resume.pdf`)."),
        ],
        ctx: Context[Any, Any],
    ) -> ResumeContentResponse:
        service = _resolve_resume_service(ctx, resume_service)
        cleaned = filename.strip()
        try:
            markdown = await service.read_resume(cleaned)
        except ResumeNotFoundError as exc:
            logger.info("Requested resume not found: %s", cleaned)
            raise ToolError(f"{exc} Call `list_resumes` to see available resume filenames.") from exc
        except (
            InvalidResumeFilenameError,
            ResumeDirectoryNotFoundError,
            ResumeParseError,
            ResumeError,
        ) as exc:
            logger.warning("Failed to read resume '%s': %s", cleaned, exc)
            raise ToolError(str(exc)) from exc

        return ResumeContentResponse(
            filename=cleaned,
            uri=f"resumes://{cleaned}",
            markdown=markdown,
        )
