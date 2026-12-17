"""Integration tests for the `search_jobs` and `save_jobs` MCP tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pymupdf
import pytest
import respx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from job_search_server.db.engine import (
    create_db_engine,
    create_session_factory,
    init_db,
)
from job_search_server.db.repository import JobRepository
from job_search_server.services.providers.jsearch import JSearchProvider
from job_search_server.services.resumes import ResumeService
from job_search_server.services.search_cache import SearchCache
from job_search_server.tools import (
    register_job_tools,
    register_resume_tools,
    register_save_tools,
    register_search_tools,
)

SEARCH_URL = "https://jsearch.p.rapidapi.com/search-v2"


async def _build_tool_server(
    tmp_path: Path,
    *,
    cache: SearchCache | None = None,
) -> tuple[MCPServer[Any], JobRepository, SearchCache, Any]:
    """Create an `MCPServer` wired with a temp SQLite repo, `SearchCache`, and `JSearchProvider`."""
    engine = create_db_engine(tmp_path / "tools_test.db")
    await init_db(engine)
    repo = JobRepository(create_session_factory(engine))
    search_cache = cache if cache is not None else SearchCache()

    async def no_sleep(_: float) -> None:
        return None

    provider = JSearchProvider("test-rapidapi-key", sleep_func=no_sleep)
    mcp = MCPServer("test-job-search-server")
    register_search_tools(mcp, provider=provider, cache=search_cache)
    register_save_tools(mcp, cache=search_cache, repository=repo)
    return mcp, repo, search_cache, engine


def _jsearch_item(
    job_id: str,
    title: str,
    company: str,
    description: str,
    salary_max: float | None = 180000.0,
) -> dict[str, Any]:
    """Build a mock raw JSearch result dict."""
    return {
        "job_id": job_id,
        "job_title": title,
        "employer_name": company,
        "job_location": "Austin, TX",
        "job_is_remote": True,
        "job_employment_type": "FULLTIME",
        "job_min_salary": 140000.0,
        "job_max_salary": salary_max,
        "job_salary_currency": "USD",
        "job_salary_period": "YEAR",
        "job_description": description,
        "job_apply_link": f"https://example.com/jobs/{job_id}",
        "job_publisher": "LinkedIn",
        "job_posted_at_datetime_utc": "2026-12-01T12:00:00Z",
    }


@respx.mock
async def test_search_then_selective_save_persists_full_descriptions(tmp_path: Path) -> None:
    """End-to-end mocked `search_jobs` -> selective `save_jobs` stores full unclipped text."""
    long_desc_1 = "Python MCP developer role. " + ("Detailed requirements and responsibilities. " * 25)
    long_desc_2 = "Backend platform role. " + ("Kubernetes and distributed SQLite systems. " * 25)

    respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "OK",
                "data": [
                    _jsearch_item("ext-1", "Senior Python Engineer", "Acme AI", long_desc_1),
                    _jsearch_item("ext-2", "Platform Engineer", "Beta Cloud", long_desc_2),
                ],
            },
        )
    )

    mcp, repo, _, engine = await _build_tool_server(tmp_path)
    try:
        search_res = await mcp.call_tool(
            "search_jobs",
            {
                "query": "Python Engineer",
                "location": "Austin, TX",
                "remote_only": True,
                "num_pages": 1,
            },
        )
        data = search_res.structured_content
        assert data is not None
        assert data["source"] == "jsearch"
        assert data["total_results"] == 2
        assert len(data["jobs"]) == 2

        # Summaries returned to Claude must be truncated and never auto-saved to SQLite.
        assert len(data["jobs"][0]["description_snippet"]) <= 300
        assert "description" not in data["jobs"][0]
        assert await repo.list_sessions() == []

        # User selectively saves only `ext-2` plus one unknown ID to verify clean reporting.
        save_res = await mcp.call_tool(
            "save_jobs",
            {
                "search_id": data["search_id"],
                "job_ids": ["ext-2", "ext-does-not-exist"],
                "notes": "Shortlisted platform role",
            },
        )
        saved = save_res.structured_content
        assert saved is not None
        assert saved["saved_count"] == 1
        assert saved["created_jobs_count"] == 1
        assert saved["updated_jobs_count"] == 0
        assert saved["unknown_job_ids"] == ["ext-does-not-exist"]
        assert len(saved["job_ids"]) == 1

        # Verify SQLite persisted the FULL unclipped description for `ext-2` only.
        full_session = await repo.get_session(
            saved["session_id"], include_full_descriptions=True
        )
        assert full_session is not None
        assert full_session.notes == "Shortlisted platform role"
        assert full_session.job_count == 1
        assert full_session.jobs[0].external_id == "ext-2"
        assert full_session.jobs[0].description == long_desc_2.strip()
    finally:
        await engine.dispose()


@respx.mock
async def test_saving_overlapping_jobs_across_two_searches_deduplicates(tmp_path: Path) -> None:
    """Saving an overlapping job from a second search updates it instead of duplicating rows."""
    respx.get(SEARCH_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "data": [
                        _jsearch_item(
                            "shared-1",
                            "Senior Engineer",
                            "Acme",
                            "Initial description",
                            salary_max=170000.0,
                        ),
                        _jsearch_item("unique-1", "ML Engineer", "Acme", "ML description"),
                    ]
                },
            ),
            httpx.Response(
                200,
                json={
                    "data": [
                        _jsearch_item(
                            "shared-1",
                            "Staff Engineer",
                            "Acme",
                            "Updated description with new scope",
                            salary_max=205000.0,
                        ),
                        _jsearch_item("unique-2", "Data Engineer", "Delta", "Data description"),
                    ]
                },
            ),
        ]
    )

    mcp, repo, _, engine = await _build_tool_server(tmp_path)
    try:
        search_1 = (await mcp.call_tool("search_jobs", {"query": "Engineer"})).structured_content
        assert search_1 is not None
        save_1 = (
            await mcp.call_tool(
                "save_jobs",
                {"search_id": search_1["search_id"], "job_ids": ["shared-1", "unique-1"]},
            )
        ).structured_content
        assert save_1 is not None
        assert save_1["created_jobs_count"] == 2
        assert save_1["updated_jobs_count"] == 0

        search_2 = (await mcp.call_tool("search_jobs", {"query": "Staff"})).structured_content
        assert search_2 is not None
        save_2 = (
            await mcp.call_tool(
                "save_jobs",
                {"search_id": search_2["search_id"], "job_ids": ["shared-1", "unique-2"]},
            )
        ).structured_content
        assert save_2 is not None
        assert save_2["saved_count"] == 2
        assert save_2["created_jobs_count"] == 1
        assert save_2["updated_jobs_count"] == 1

        # 3 unique jobs in DB, 2 sessions total, and `shared-1` linked to both sessions.
        all_saved = await repo.list_saved_jobs(limit=20)
        assert len(all_saved) == 3

        sessions = await repo.list_sessions()
        assert len(sessions) == 2

        shared_job_db_id = save_1["job_ids"][0]
        shared_record = await repo.get_job(shared_job_db_id)
        assert shared_record is not None
        assert shared_record.title == "Staff Engineer"
        assert shared_record.salary_max == 205000.0
        assert shared_record.session_ids == [save_1["session_id"], save_2["session_id"]]
    finally:
        await engine.dispose()


@pytest.mark.parametrize("bad_num_pages", [0, 4])
async def test_search_jobs_rejects_invalid_num_pages(tmp_path: Path, bad_num_pages: int) -> None:
    """Verify `num_pages` outside 1-3 is rejected cleanly with `ToolError`."""
    mcp, _, _, engine = await _build_tool_server(tmp_path)
    try:
        with pytest.raises(ToolError):
            await mcp.call_tool("search_jobs", {"query": "Python", "num_pages": bad_num_pages})
    finally:
        await engine.dispose()


@respx.mock
async def test_save_jobs_expired_search_id_and_unknown_job_ids(tmp_path: Path) -> None:
    """Verify expired `search_id`, empty `job_ids`, and all-unknown `job_ids` return `ToolError`."""
    now = [100.0]
    cache = SearchCache(ttl_seconds=60.0, clock=lambda: now[0])

    respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={"data": [_jsearch_item("real-1", "Backend Dev", "Acme", "Full desc")]},
        )
    )

    mcp, repo, _, engine = await _build_tool_server(tmp_path, cache=cache)
    try:
        search_data = (await mcp.call_tool("search_jobs", {"query": "Backend"})).structured_content
        assert search_data is not None
        search_id = search_data["search_id"]

        # Empty `job_ids` rejected.
        with pytest.raises(ToolError, match="at least one"):
            await mcp.call_tool("save_jobs", {"search_id": search_id, "job_ids": []})

        # All-unknown `job_ids` rejected without creating an empty session.
        with pytest.raises(ToolError, match="None of the requested"):
            await mcp.call_tool("save_jobs", {"search_id": search_id, "job_ids": ["nope-999"]})
        assert await repo.list_sessions() == []

        # Expired `search_id` rejected with guidance to re-run `search_jobs`.
        now[0] = 200.0
        with pytest.raises(ToolError, match="expired"):
            await mcp.call_tool("save_jobs", {"search_id": search_id, "job_ids": ["real-1"]})
    finally:
        await engine.dispose()


@respx.mock
async def test_search_jobs_surfaces_provider_rate_limit_and_auth_errors(tmp_path: Path) -> None:
    """Verify RapidAPI 429 and 401 failures surface actionable `ToolError` messages."""
    respx.get(SEARCH_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "30"}, json={"message": "Quota exceeded"}),
            httpx.Response(401, json={"message": "Invalid API key"}),
        ]
    )

    mcp, _, _, engine = await _build_tool_server(tmp_path)
    try:
        with pytest.raises(ToolError, match="429") as rate_exc:
            await mcp.call_tool("search_jobs", {"query": "Python"})
        assert "30s" in str(rate_exc.value)

        with pytest.raises(ToolError, match="401"):
            await mcp.call_tool("search_jobs", {"query": "Python"})
    finally:
        await engine.dispose()


def _create_sample_pdf(path: Path, lines: list[str]) -> None:
    """Generate a minimal valid PDF resume on disk using `pymupdf`."""
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72.0
    for idx, line in enumerate(lines):
        fontsize = 18 if idx == 0 else 11
        page.insert_text((72.0, y), line, fontsize=fontsize)
        y += fontsize + 10
    doc.save(path)
    doc.close()


async def test_read_only_resume_tools_list_read_and_error_paths(tmp_path: Path) -> None:
    """Verify `list_resumes` and `read_resume` tools return structured data and clean errors."""
    resume_dir = tmp_path / "resumes"
    resume_dir.mkdir()
    _create_sample_pdf(
        resume_dir / "alex.pdf",
        ["Alex Rivera", "Senior Python Engineer", "Skills: Python, SQLAlchemy, FastMCP"],
    )
    (resume_dir / "notes.txt").write_text("ignore", encoding="utf-8")

    mcp = MCPServer("test-resume-tools")
    register_resume_tools(mcp, resume_service=ResumeService(resume_dir))

    listed = (await mcp.call_tool("list_resumes", {})).structured_content
    assert listed is not None
    assert listed["count"] == 1
    assert listed["resumes"][0]["filename"] == "alex.pdf"
    assert listed["resumes"][0]["uri"] == "resumes://alex.pdf"

    content = (await mcp.call_tool("read_resume", {"filename": "alex.pdf"})).structured_content
    assert content is not None
    assert content["filename"] == "alex.pdf"
    assert content["uri"] == "resumes://alex.pdf"
    assert "Alex Rivera" in content["markdown"]
    assert "SQLAlchemy" in content["markdown"]

    with pytest.raises(ToolError, match="list_resumes"):
        await mcp.call_tool("read_resume", {"filename": "missing.pdf"})

    with pytest.raises(ToolError, match="not allowed"):
        await mcp.call_tool("read_resume", {"filename": "../secret.pdf"})


@respx.mock
async def test_read_only_job_tools_tiered_detail_latest_and_errors(tmp_path: Path) -> None:
    """Verify `list_sessions`, `get_session` (summary/full/latest), `list_saved_jobs`, and `get_saved_job`."""
    long_desc = "Python MCP Engineer role. " + ("Detailed responsibilities and requirements. " * 20)
    respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={"data": {"jobs": [_jsearch_item("job-1", "Senior Python Dev", "Acme AI", long_desc)]}},
        )
    )

    mcp, repo, _, engine = await _build_tool_server(tmp_path)
    register_job_tools(mcp, repository=repo)
    try:
        # Empty DB checks
        empty_sessions = (await mcp.call_tool("list_sessions", {})).structured_content
        assert empty_sessions is not None
        assert empty_sessions["count"] == 0

        with pytest.raises(ToolError, match="No saved search sessions"):
            await mcp.call_tool("get_session", {"session_id": "latest"})

        # Seed via search -> save
        search_res = (await mcp.call_tool("search_jobs", {"query": "Python"})).structured_content
        assert search_res is not None
        save_res = (
            await mcp.call_tool(
                "save_jobs",
                {
                    "search_id": search_res["search_id"],
                    "job_ids": ["job-1"],
                    "notes": "Read-only tool test",
                },
            )
        ).structured_content
        assert save_res is not None
        session_id = save_res["session_id"]
        db_job_id = save_res["job_ids"][0]

        sessions = (await mcp.call_tool("list_sessions", {})).structured_content
        assert sessions is not None
        assert sessions["count"] == 1
        assert sessions["sessions"][0]["id"] == session_id

        # Summary mode (default)
        summary = (await mcp.call_tool("get_session", {"session_id": session_id})).structured_content
        assert summary is not None
        assert "description_snippet" in summary["jobs"][0]
        assert "description" not in summary["jobs"][0]
        assert len(summary["jobs"][0]["description_snippet"]) <= 300

        # Full mode with `"latest"`
        full = (
            await mcp.call_tool(
                "get_session",
                {"session_id": "latest", "include_full_descriptions": True},
            )
        ).structured_content
        assert full is not None
        assert full["jobs"][0]["description"] == long_desc.strip()

        # Saved jobs list & detail
        saved_list = (await mcp.call_tool("list_saved_jobs", {"limit": 10})).structured_content
        assert saved_list is not None
        assert saved_list["count"] == 1
        assert "description_snippet" in saved_list["jobs"][0]

        saved_detail = (
            await mcp.call_tool("get_saved_job", {"job_id": db_job_id})
        ).structured_content
        assert saved_detail is not None
        assert saved_detail["id"] == db_job_id
        assert saved_detail["description"] == long_desc.strip()
        assert saved_detail["session_ids"] == [session_id]

        # Error paths
        with pytest.raises(ToolError, match="not found"):
            await mcp.call_tool("get_session", {"session_id": 999})
        with pytest.raises(ToolError, match="positive integer"):
            await mcp.call_tool("get_session", {"session_id": "abc"})
        with pytest.raises(ToolError, match="not found"):
            await mcp.call_tool("get_saved_job", {"job_id": 999})
    finally:
        await engine.dispose()
