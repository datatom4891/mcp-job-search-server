"""Main MCP server wiring, lifespan management, and stdio entrypoint."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError
from sqlalchemy.ext.asyncio import AsyncEngine

from job_search_server.config import AppSettings, get_settings
from job_search_server.db.engine import (
    create_db_engine,
    create_session_factory,
    init_db,
)
from job_search_server.db.repository import JobRepository
from job_search_server.logging_config import configure_logging
from job_search_server.prompts import (
    register_market_analysis_prompt,
    register_match_report_prompt,
    register_recommender_prompt,
)
from job_search_server.resources import (
    register_job_resources,
    register_resume_resources,
)
from job_search_server.services.providers.base import JobSearchProvider
from job_search_server.services.providers.jsearch import (
    JSearchProvider,
    create_jsearch_http_client,
)
from job_search_server.services.resumes import ResumeService
from job_search_server.services.search_cache import SearchCache
from job_search_server.tools import (
    register_job_tools,
    register_resume_tools,
    register_save_tools,
    register_search_tools,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class AppContext:
    """Runtime services initialized for the lifetime of the MCP server."""

    settings: AppSettings
    engine: AsyncEngine
    repository: JobRepository
    http_client: httpx.AsyncClient
    provider: JobSearchProvider
    search_cache: SearchCache
    resume_service: ResumeService


def create_server(
    settings: AppSettings | None = None,
    *,
    provider: JobSearchProvider | None = None,
    search_cache: SearchCache | None = None,
    resume_service: ResumeService | None = None,
) -> MCPServer[AppContext]:
    """Construct and wire the complete `job-search-server` `MCPServer` instance.

    Dependencies are lazily initialized inside the server lifespan so importing this
    module has no database or network side effects and writes nothing to `stdout`.
    Optional overrides simplify end-to-end integration tests.
    """
    active_context: list[AppContext] = []

    def _require_context() -> AppContext:
        if not active_context:
            raise ResourceError("Job Search MCP server lifespan is not active.")
        return active_context[0]

    def _get_repository() -> JobRepository:
        return _require_context().repository

    def _get_resume_service() -> ResumeService:
        return _require_context().resume_service

    @asynccontextmanager
    async def app_lifespan(_server: MCPServer[AppContext]) -> AsyncIterator[AppContext]:
        resolved_settings = settings if settings is not None else get_settings()
        configure_logging(resolved_settings.log_level)
        logger.info(
            "Starting job-search-server (db=%s, resumes=%s, jsearch_host=%s)",
            resolved_settings.job_db_path,
            resolved_settings.resume_dir,
            resolved_settings.jsearch_host,
        )

        engine: AsyncEngine | None = None
        http_client: httpx.AsyncClient | None = None
        try:
            engine = create_db_engine(resolved_settings.job_db_path)
            await init_db(engine)
            repository = JobRepository(create_session_factory(engine))

            http_client = create_jsearch_http_client()
            active_provider: JobSearchProvider = (
                provider
                if provider is not None
                else JSearchProvider(
                    api_key=resolved_settings.rapidapi_key,
                    host=resolved_settings.jsearch_host,
                    client=http_client,
                )
            )
            active_cache = search_cache if search_cache is not None else SearchCache()
            active_resumes = (
                resume_service
                if resume_service is not None
                else ResumeService(resolved_settings.resume_dir)
            )

            app_ctx = AppContext(
                settings=resolved_settings,
                engine=engine,
                repository=repository,
                http_client=http_client,
                provider=active_provider,
                search_cache=active_cache,
                resume_service=active_resumes,
            )
            active_context.clear()
            active_context.append(app_ctx)
            yield app_ctx
        finally:
            active_context.clear()
            logger.info("Shutting down job-search-server...")
            if http_client is not None:
                await http_client.aclose()
            if engine is not None:
                await engine.dispose()
            logger.info("Shutdown complete.")

    server = MCPServer(
        name="job-search-server",
        title="Job Search MCP Server",
        description=(
            "Local MCP server for job searching via JSearch, user-selected SQLite search "
            "session tracking, local PDF resume Markdown parsing, and career analysis prompts."
        ),
        lifespan=app_lifespan,
    )

    # Register all tools, resources, and prompts.
    register_search_tools(server)
    register_save_tools(server)
    register_resume_tools(server)
    register_job_tools(server)
    register_resume_resources(server, resume_service=_get_resume_service)
    register_job_resources(server, repository=_get_repository)
    register_market_analysis_prompt(server, repository=_get_repository)
    register_recommender_prompt(
        server,
        repository=_get_repository,
        resume_service=_get_resume_service,
    )
    register_match_report_prompt(
        server,
        repository=_get_repository,
        resume_service=_get_resume_service,
    )

    return server


# Default server instance discovered by `mcp dev src/job_search_server/server.py`.
mcp = create_server()


def main() -> None:
    """Run the Job Search MCP server over `stdio` transport."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
