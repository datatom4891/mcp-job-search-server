"""Unit and integration tests for `resumes://` and `jobs://` MCP resources."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import (
    ResourceError,
    ResourceNotFoundError,
    UnexpectedResourceError,
)

from job_search_server.db.engine import (
    create_db_engine,
    create_session_factory,
    init_db,
)
from job_search_server.db.repository import JobRepository
from job_search_server.resources import (
    register_job_resources,
    register_resume_resources,
)
from job_search_server.schemas import JobRecord, SearchFilters
from job_search_server.services.resumes import ResumeService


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


def _make_job(
    external_id: str,
    title: str,
    company: str,
    description: str,
    *,
    salary_min: float | None = 140000.0,
    salary_max: float | None = 185000.0,
) -> JobRecord:
    """Build a canonical `JobRecord` for seeding SQLite in resource tests."""
    return JobRecord(
        source="jsearch",
        external_id=external_id,
        title=title,
        company=company,
        location="Austin, TX",
        is_remote=True,
        employment_type="FULLTIME",
        salary_min=salary_min,
        salary_max=salary_max,
        salary_currency="USD",
        salary_period="YEAR",
        description=description,
        apply_url=f"https://example.com/jobs/{external_id}",
        publisher="LinkedIn",
        posted_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )


async def _build_resource_server(
    tmp_path: Path,
    *,
    resume_dir: Path | None = None,
    use_callables: bool = False,
) -> tuple[MCPServer[Any], JobRepository, ResumeService, Any]:
    """Create an `MCPServer` with all `resumes://` and `jobs://` resources registered."""
    engine = create_db_engine(tmp_path / "resources_test.db")
    await init_db(engine)
    repo = JobRepository(create_session_factory(engine))

    target_resume_dir = resume_dir if resume_dir is not None else (tmp_path / "resumes")
    if resume_dir is None:
        target_resume_dir.mkdir()
    resume_service = ResumeService(target_resume_dir)

    mcp = MCPServer("test-resources-server")
    if use_callables:
        register_resume_resources(mcp, resume_service=lambda: resume_service)
        register_job_resources(mcp, repository=lambda: repo)
    else:
        register_resume_resources(mcp, resume_service=resume_service)
        register_job_resources(mcp, repository=repo)
    return mcp, repo, resume_service, engine


async def test_all_seven_resources_and_templates_are_registered(tmp_path: Path) -> None:
    """Verify all 3 static resources and 4 templates are discoverable with expected MIME types."""
    mcp, _, _, engine = await _build_resource_server(tmp_path)
    try:
        static_resources = await mcp.list_resources()
        templates = await mcp.list_resource_templates()

        static_by_uri = {str(r.uri): r.mime_type for r in static_resources}
        templates_by_uri = {t.uri_template: t.mime_type for t in templates}

        assert static_by_uri == {
            "resumes://list": "application/json",
            "jobs://sessions": "application/json",
            "jobs://saved": "application/json",
        }
        assert templates_by_uri == {
            "resumes://{filename}": "text/markdown",
            "jobs://sessions/{session_id}": "application/json",
            "jobs://sessions/{session_id}/full": "application/json",
            "jobs://saved/{job_id}": "application/json",
        }
    finally:
        await engine.dispose()


async def test_resume_list_and_markdown_resources(tmp_path: Path) -> None:
    """Verify `resumes://list` returns JSON metadata and `resumes://{filename}` returns Markdown."""
    mcp, _, resume_service, engine = await _build_resource_server(tmp_path)
    try:
        resume_dir = resume_service.resume_dir
        _create_sample_pdf(
            resume_dir / "alex_backend.pdf",
            [
                "Alex Rivera",
                "Summary",
                "Senior Python engineer building MCP servers and async SQLite backends.",
                "Skills",
                "Python, SQLAlchemy, Pydantic, FastMCP, Docker",
            ],
        )
        _create_sample_pdf(
            resume_dir / "Alex Data.pdf",
            ["Alex Rivera", "Data Platform Lead"],
        )
        (resume_dir / "ignore.txt").write_text("not a pdf", encoding="utf-8")

        # 1. Static `resumes://list` returns valid JSON with both PDFs.
        list_contents = list(await mcp.read_resource("resumes://list"))
        assert len(list_contents) == 1
        assert list_contents[0].mime_type == "application/json"

        list_payload = json.loads(list_contents[0].content)
        assert list_payload["count"] == 2
        filenames = [entry["filename"] for entry in list_payload["resumes"]]
        assert filenames == ["Alex Data.pdf", "alex_backend.pdf"]
        assert list_payload["resumes"][0]["uri"] == "resumes://Alex Data.pdf"
        assert list_payload["resumes"][1]["uri"] == "resumes://alex_backend.pdf"
        assert list_payload["resumes"][1]["size_bytes"] > 0
        assert "last_modified" in list_payload["resumes"][1]

        # 2. Template `resumes://{filename}` returns structured Markdown.
        md_contents = list(await mcp.read_resource("resumes://alex_backend.pdf"))
        assert len(md_contents) == 1
        assert md_contents[0].mime_type == "text/markdown"
        markdown = md_contents[0].content
        assert isinstance(markdown, str)
        assert "Alex Rivera" in markdown
        assert "SQLAlchemy" in markdown

        # 3. Percent-encoded filename with spaces resolves cleanly.
        spaced_contents = list(await mcp.read_resource("resumes://Alex%20Data.pdf"))
        assert spaced_contents[0].mime_type == "text/markdown"
        assert "Data Platform Lead" in spaced_contents[0].content
    finally:
        await engine.dispose()


async def test_jobs_resources_payloads_and_tiered_detail(tmp_path: Path) -> None:
    """Verify all 5 `jobs://` resources return valid JSON and enforce tiered description detail."""
    long_desc_1 = (
        "Senior Python MCP Engineer. "
        + ("Build resilient async services with SQLAlchemy, httpx, and FastMCP. " * 15)
    ).strip()
    long_desc_2 = (
        "Staff Distributed Systems Engineer. "
        + ("Design low-latency storage engines and SQLite WAL replication pipelines. " * 15)
    ).strip()
    assert len(long_desc_1) > 400
    assert len(long_desc_2) > 400

    mcp, repo, _, engine = await _build_resource_server(tmp_path, use_callables=True)
    try:
        # Seed two sessions with one overlapping job to test deduplication & linked session_ids.
        save_1 = await repo.save_search_session(
            filters=SearchFilters(query="Python Engineer", location="Austin, TX", remote_only=True),
            source="jsearch",
            jobs=[_make_job("ext-1", "Senior Python Engineer", "Acme AI", long_desc_1)],
            notes="Initial remote search",
        )
        save_2 = await repo.save_search_session(
            filters=SearchFilters(query="Systems Engineer", location="Remote"),
            source="jsearch",
            jobs=[
                _make_job(
                    "ext-1",
                    "Principal Python Engineer",
                    "Acme AI",
                    long_desc_1,
                    salary_max=215000.0,
                ),
                _make_job("ext-2", "Staff Systems Engineer", "Beta Cloud", long_desc_2),
            ],
            notes="Follow-up systems search",
        )

        # 1. `jobs://sessions` lists sessions newest-first with counts.
        sessions_res = list(await mcp.read_resource("jobs://sessions"))
        assert sessions_res[0].mime_type == "application/json"
        sessions_data = json.loads(sessions_res[0].content)
        assert sessions_data["count"] == 2
        assert [s["id"] for s in sessions_data["sessions"]] == [save_2.session_id, save_1.session_id]
        assert sessions_data["sessions"][0]["job_count"] == 2
        assert sessions_data["sessions"][0]["notes"] == "Follow-up systems search"
        assert sessions_data["sessions"][1]["job_count"] == 1
        assert sessions_data["sessions"][1]["filters"]["remote_only"] is True

        # 2. `jobs://sessions/{session_id}` returns concise summaries (truncated snippets only).
        session_summary_res = list(await mcp.read_resource(f"jobs://sessions/{save_2.session_id}"))
        assert session_summary_res[0].mime_type == "application/json"
        session_summary = json.loads(session_summary_res[0].content)
        assert session_summary["id"] == save_2.session_id
        assert session_summary["job_count"] == 2
        assert len(session_summary["jobs"]) == 2
        for item in session_summary["jobs"]:
            assert "description_snippet" in item
            assert "description" not in item
            assert len(item["description_snippet"]) <= 300
            assert item["description_snippet"].endswith("...")

        # 3. `jobs://sessions/{session_id}/full` returns full unclipped descriptions.
        session_full_res = list(await mcp.read_resource(f"jobs://sessions/{save_2.session_id}/full"))
        assert session_full_res[0].mime_type == "application/json"
        session_full = json.loads(session_full_res[0].content)
        assert session_full["id"] == save_2.session_id
        assert len(session_full["jobs"]) == 2
        descriptions_by_ext = {j["external_id"]: j["description"] for j in session_full["jobs"]}
        assert descriptions_by_ext["ext-1"] == long_desc_1
        assert descriptions_by_ext["ext-2"] == long_desc_2
        for item in session_full["jobs"]:
            assert "description_snippet" not in item

        # 4. `jobs://saved` lists unique saved jobs as concise summaries.
        saved_res = list(await mcp.read_resource("jobs://saved"))
        assert saved_res[0].mime_type == "application/json"
        saved_data = json.loads(saved_res[0].content)
        assert saved_data["count"] == 2
        for item in saved_data["jobs"]:
            assert "description_snippet" in item
            assert "description" not in item
            assert len(item["description_snippet"]) <= 300

        # 5. `jobs://saved/{job_id}` returns full job record + associated session IDs.
        shared_job_id = save_1.job_ids[0]
        job_detail_res = list(await mcp.read_resource(f"jobs://saved/{shared_job_id}"))
        assert job_detail_res[0].mime_type == "application/json"
        job_detail = json.loads(job_detail_res[0].content)
        assert job_detail["id"] == shared_job_id
        assert job_detail["title"] == "Principal Python Engineer"
        assert job_detail["salary_max"] == 215000.0
        assert job_detail["description"] == long_desc_1
        assert "description_snippet" not in job_detail
        assert job_detail["session_ids"] == [save_1.session_id, save_2.session_id]
    finally:
        await engine.dispose()


async def test_resume_resource_error_handling(tmp_path: Path) -> None:
    """Verify nonexistent filenames, non-PDFs, traversal attempts, and missing dir fail cleanly."""
    mcp, _, _, engine = await _build_resource_server(tmp_path)
    try:
        # Missing PDF file -> ResourceNotFoundError with hint.
        with pytest.raises(ResourceNotFoundError, match="resumes://list") as missing_exc:
            await mcp.read_resource("resumes://does_not_exist.pdf")
        assert not isinstance(missing_exc.value, UnexpectedResourceError)

        # Non-PDF file -> ResourceError (anticipated, not a crash).
        with pytest.raises(ResourceError, match=r"\.pdf") as ext_exc:
            await mcp.read_resource("resumes://notes.txt")
        assert not isinstance(ext_exc.value, UnexpectedResourceError)

        # Path traversal attempt -> rejected by SDK ResourceSecurity or ResumeService.
        with pytest.raises(ResourceError) as trav_exc:
            await mcp.read_resource("resumes://%2e%2e%2fsecret.pdf")
        assert not isinstance(trav_exc.value, UnexpectedResourceError)
    finally:
        await engine.dispose()

    # Missing RESUME_DIR -> clean ResourceError on both static list and template read.
    missing_dir = tmp_path / "missing_resume_folder"
    mcp_missing, _, _, engine_missing = await _build_resource_server(
        tmp_path / "missing_case",
        resume_dir=missing_dir,
    )
    try:
        with pytest.raises(ResourceError, match="does not exist") as list_err:
            await mcp_missing.read_resource("resumes://list")
        assert not isinstance(list_err.value, UnexpectedResourceError)

        with pytest.raises(ResourceError, match="does not exist") as read_err:
            await mcp_missing.read_resource("resumes://any.pdf")
        assert not isinstance(read_err.value, UnexpectedResourceError)
    finally:
        await engine_missing.dispose()


@pytest.mark.parametrize(
    "uri",
    [
        "jobs://sessions/999",
        "jobs://sessions/999/full",
        "jobs://saved/999",
    ],
)
async def test_job_resources_nonexistent_ids_raise_not_found(tmp_path: Path, uri: str) -> None:
    """Verify nonexistent `session_id` and `job_id` raise `ResourceNotFoundError`."""
    mcp, _, _, engine = await _build_resource_server(tmp_path)
    try:
        with pytest.raises(ResourceNotFoundError, match="not found") as exc:
            await mcp.read_resource(uri)
        assert not isinstance(exc.value, UnexpectedResourceError)
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "uri",
    [
        "jobs://sessions/abc",
        "jobs://sessions/0",
        "jobs://sessions/-3",
        "jobs://sessions/abc/full",
        "jobs://saved/not-an-int",
        "jobs://saved/0",
    ],
)
async def test_job_resources_invalid_ids_raise_resource_error(tmp_path: Path, uri: str) -> None:
    """Verify non-integer or non-positive IDs raise anticipated `ResourceError`."""
    mcp, _, _, engine = await _build_resource_server(tmp_path)
    try:
        with pytest.raises(ResourceError, match="positive integer") as exc:
            await mcp.read_resource(uri)
        assert not isinstance(exc.value, UnexpectedResourceError)
    finally:
        await engine.dispose()
