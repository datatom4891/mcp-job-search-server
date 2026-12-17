"""Unit and integration tests for MCP prompts (`job_market_analysis`, `personalized_job_recommender`, `create_match_report`)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from mcp.server.mcpserver import MCPServer

from job_search_server.db.engine import (
    create_db_engine,
    create_session_factory,
    init_db,
)
from job_search_server.db.repository import JobRepository
from job_search_server.prompts import (
    register_market_analysis_prompt,
    register_match_report_prompt,
    register_recommender_prompt,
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
    salary_min: float | None = 150000.0,
    salary_max: float | None = 195000.0,
) -> JobRecord:
    """Create a canonical `JobRecord` for seeding SQLite in prompt tests."""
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


def _prompt_text(result: Any) -> str:
    """Extract concatenated text from a `GetPromptResult`."""
    assert result.messages
    parts: list[str] = []
    for message in result.messages:
        assert message.content.type == "text"
        parts.append(message.content.text)
    return "\n".join(parts)


async def _build_prompt_server(
    tmp_path: Path,
    *,
    use_callables: bool = False,
) -> tuple[MCPServer[Any], JobRepository, ResumeService, Any]:
    """Create an `MCPServer` with all three prompts registered."""
    engine = create_db_engine(tmp_path / "prompts_test.db")
    await init_db(engine)
    repo = JobRepository(create_session_factory(engine))

    resume_dir = tmp_path / "resumes"
    resume_dir.mkdir()
    resume_service = ResumeService(resume_dir)

    mcp = MCPServer("test-prompts-server")
    if use_callables:
        register_market_analysis_prompt(mcp, repository=lambda: repo)
        register_recommender_prompt(
            mcp,
            repository=lambda: repo,
            resume_service=lambda: resume_service,
        )
        register_match_report_prompt(
            mcp,
            repository=lambda: repo,
            resume_service=lambda: resume_service,
        )
    else:
        register_market_analysis_prompt(mcp, repository=repo)
        register_recommender_prompt(mcp, repository=repo, resume_service=resume_service)
        register_match_report_prompt(mcp, repository=repo, resume_service=resume_service)

    return mcp, repo, resume_service, engine


async def test_all_three_prompts_registered_with_expected_arguments(tmp_path: Path) -> None:
    """Verify all 3 prompts and their required/optional argument metadata are registered."""
    mcp, _, _, engine = await _build_prompt_server(tmp_path)
    try:
        prompts = await mcp.list_prompts()
        by_name = {p.name: p for p in prompts}
        assert set(by_name.keys()) == {
            "job_market_analysis",
            "personalized_job_recommender",
            "create_match_report",
        }

        market_args = {a.name: a.required for a in (by_name["job_market_analysis"].arguments or [])}
        assert market_args == {
            "session_id": False,
            "role": False,
            "location": False,
            "remote_only": False,
        }

        rec_args = {
            a.name: a.required for a in (by_name["personalized_job_recommender"].arguments or [])
        }
        assert rec_args == {
            "resume_filename": True,
            "session_id": False,
            "top_n": False,
            "preferences": False,
        }

        match_args = {a.name: a.required for a in (by_name["create_match_report"].arguments or [])}
        assert match_args == {
            "resume_filename": True,
            "job_id": True,
        }
    finally:
        await engine.dispose()


async def test_market_analysis_embeds_explicit_session_and_latest(tmp_path: Path) -> None:
    """Verify `job_market_analysis` directly embeds full descriptions for explicit ID and `'latest'`."""
    desc_1 = "First session full job description with Kubernetes and Python." + (" Extra detail." * 30)
    desc_2 = "Latest session full job description with Rust and SQLite WAL." + (" Deep scope." * 30)

    mcp, repo, _, engine = await _build_prompt_server(tmp_path, use_callables=True)
    try:
        save_1 = await repo.save_search_session(
            filters=SearchFilters(query="Backend Engineer", location="Austin, TX"),
            source="jsearch",
            jobs=[_make_job("ext-1", "Senior Backend Engineer", "Acme AI", desc_1)],
        )
        save_2 = await repo.save_search_session(
            filters=SearchFilters(query="Systems Engineer", remote_only=True),
            source="jsearch",
            jobs=[_make_job("ext-2", "Staff Systems Engineer", "Beta Cloud", desc_2)],
        )

        # Explicit session_id embeds full unclipped description + all 6 required sections.
        res_explicit = await mcp.get_prompt(
            "job_market_analysis",
            {"session_id": str(save_1.session_id)},
        )
        text_explicit = _prompt_text(res_explicit)
        assert f"jobs://sessions/{save_1.session_id}/full" in text_explicit
        assert desc_1 in text_explicit
        for section in (
            "Market Overview & Sample Size",
            "Top Technical & Domain Skills",
            "Seniority & Experience Expectations",
            "Compensation Trends",
            "Work Arrangement Split & Notable Employers",
            "Key Takeaways & Positioning Advice",
        ):
            assert section in text_explicit

        # `session_id="latest"` resolves to `save_2`.
        res_latest = await mcp.get_prompt("job_market_analysis", {"session_id": "latest"})
        text_latest = _prompt_text(res_latest)
        assert f"jobs://sessions/{save_2.session_id}/full" in text_latest
        assert desc_2 in text_latest
        assert "Beta Cloud" in text_latest
    finally:
        await engine.dispose()


async def test_market_analysis_role_location_and_unscoped_fallback(tmp_path: Path) -> None:
    """Verify role+location branch invokes `search_jobs` guidance and empty args ask for scope."""
    mcp, repo, _, engine = await _build_prompt_server(tmp_path)
    try:
        await repo.save_search_session(
            filters=SearchFilters(query="ML Engineer", location="Seattle, WA"),
            source="jsearch",
            jobs=[_make_job("ml-1", "ML Engineer", "Gamma Labs", "PyTorch and LLM systems")],
        )

        # Branch 2: role + location="remote" -> instructs `search_jobs` & sets remote_only=true.
        res_role = await mcp.get_prompt(
            "job_market_analysis",
            {"role": "Staff Python Engineer", "location": "remote"},
        )
        text_role = _prompt_text(res_role)
        assert "Staff Python Engineer" in text_role
        assert "search_jobs" in text_role
        assert "`true`" in text_role
        assert "ML Engineer" in text_role  # lightweight existing sessions list included
        assert "Compensation Trends" in text_role

        # Branch 3: neither session_id nor role -> asks user to pick saved session or role+location.
        res_empty = await mcp.get_prompt("job_market_analysis", {"session_id": "", "role": "  "})
        text_empty = _prompt_text(res_empty)
        assert "jobs://sessions" in text_empty
        assert "ML Engineer" in text_empty
        assert "ask me to clarify" in text_empty
        assert "search_jobs" in text_empty
    finally:
        await engine.dispose()


async def test_market_analysis_missing_and_invalid_session_errors(tmp_path: Path) -> None:
    """Verify graceful error guidance for nonexistent, invalid, or empty `'latest'` session."""
    mcp, _, _, engine = await _build_prompt_server(tmp_path)
    try:
        # Empty DB + "latest"
        res_latest = await mcp.get_prompt("job_market_analysis", {"session_id": "latest"})
        text_latest = _prompt_text(res_latest)
        assert "no saved search sessions exist" in text_latest.lower()

        # Nonexistent numeric session_id
        res_missing = await mcp.get_prompt("job_market_analysis", {"session_id": "999"})
        text_missing = _prompt_text(res_missing)
        assert "999" in text_missing
        assert "not found" in text_missing.lower()

        # Non-integer session_id
        res_bad = await mcp.get_prompt("job_market_analysis", {"session_id": "not-a-number"})
        text_bad = _prompt_text(res_bad)
        assert "positive integer" in text_bad.lower()
    finally:
        await engine.dispose()


async def test_recommender_direct_embed_latest_and_omitted_session(tmp_path: Path) -> None:
    """Verify `personalized_job_recommender` across explicit session, `'latest'`, and omitted session."""
    mcp, repo, resume_service, engine = await _build_prompt_server(tmp_path)
    try:
        _create_sample_pdf(
            resume_service.resume_dir / "alex_resume.pdf",
            [
                "Alex Rivera",
                "Senior Backend Engineer",
                "Skills: Python, SQLAlchemy, FastMCP, Docker, Kubernetes",
            ],
        )
        save_1 = await repo.save_search_session(
            filters=SearchFilters(query="Python Engineer", remote_only=True),
            source="jsearch",
            jobs=[_make_job("py-1", "Senior Python Engineer", "Acme AI", "Build async Python APIs")],
        )
        save_2 = await repo.save_search_session(
            filters=SearchFilters(query="Platform Engineer", location="Remote"),
            source="jsearch",
            jobs=[
                _make_job(
                    "plat-1",
                    "Staff Platform Engineer",
                    "Delta Cloud",
                    "Lead Kubernetes and developer platform infrastructure",
                )
            ],
        )

        # 1. Explicit session_id + top_n + preferences
        res_direct = await mcp.get_prompt(
            "personalized_job_recommender",
            {
                "resume_filename": "alex_resume.pdf",
                "session_id": str(save_1.session_id),
                "top_n": "3",
                "preferences": "Remote only, $180k+ base",
            },
        )
        text_direct = _prompt_text(res_direct)
        assert "Alex Rivera" in text_direct
        assert "Build async Python APIs" in text_direct
        assert "Remote only, $180k+ base" in text_direct
        assert "Top 3 Ranked Recommendations" in text_direct
        for section in (
            "Candidate Profile Snapshot",
            "Stretch Opportunities",
            "Suggested Next `search_jobs` Queries",
        ):
            assert section in text_direct

        # 2. `session_id="latest"` resolves `save_2`
        res_latest = await mcp.get_prompt(
            "personalized_job_recommender",
            {"resume_filename": "alex_resume.pdf", "session_id": "latest"},
        )
        text_latest = _prompt_text(res_latest)
        assert f"jobs://sessions/{save_2.session_id}/full" in text_latest
        assert "Delta Cloud" in text_latest
        assert "Top 5 Ranked Recommendations" in text_latest

        # 3. Omitted `session_id` embeds resume + lightweight session list and asks user to pick
        res_omitted = await mcp.get_prompt(
            "personalized_job_recommender",
            {"resume_filename": "alex_resume.pdf"},
        )
        text_omitted = _prompt_text(res_omitted)
        assert "Alex Rivera" in text_omitted
        assert "jobs://sessions" in text_omitted
        assert "Platform Engineer" in text_omitted
        assert "Python Engineer" in text_omitted
        assert "which saved session" in text_omitted.lower()
    finally:
        await engine.dispose()


async def test_recommender_missing_resume_and_missing_session_errors(tmp_path: Path) -> None:
    """Verify graceful error guidance when resume or session cannot be loaded."""
    mcp, _, resume_service, engine = await _build_prompt_server(tmp_path)
    try:
        _create_sample_pdf(resume_service.resume_dir / "valid.pdf", ["Jordan Lee", "Python Dev"])

        # Missing resume lists available resumes cleanly.
        res_no_resume = await mcp.get_prompt(
            "personalized_job_recommender",
            {"resume_filename": "missing.pdf"},
        )
        text_no_resume = _prompt_text(res_no_resume)
        assert "not found" in text_no_resume.lower()
        assert "valid.pdf" in text_no_resume

        # Valid resume + nonexistent session_id embeds resume and explains session error.
        res_no_session = await mcp.get_prompt(
            "personalized_job_recommender",
            {"resume_filename": "valid.pdf", "session_id": "404"},
        )
        text_no_session = _prompt_text(res_no_session)
        assert "Jordan Lee" in text_no_session
        assert "404" in text_no_session
        assert "not found" in text_no_session.lower()
    finally:
        await engine.dispose()


async def test_match_report_embeds_resume_and_full_job_with_no_fabrication_rule(
    tmp_path: Path,
) -> None:
    """Verify `create_match_report` embeds resume Markdown + full job and enforces all 6 sections."""
    full_desc = (
        "Seeking Staff Python Engineer with 5+ years SQLAlchemy, async httpx, MCP protocol, "
        "and distributed SQLite experience."
        + (" Additional production ownership details." * 15)
    )
    mcp, repo, resume_service, engine = await _build_prompt_server(tmp_path)
    try:
        _create_sample_pdf(
            resume_service.resume_dir / "alex.pdf",
            [
                "Alex Rivera",
                "Experience: 6 years Python, SQLAlchemy, asyncio, FastAPI",
                "Built local MCP servers and automated test pipelines.",
            ],
        )
        saved = await repo.save_search_session(
            filters=SearchFilters(query="Staff Python"),
            source="jsearch",
            jobs=[_make_job("staff-1", "Staff Python Engineer", "Acme AI", full_desc)],
        )
        db_job_id = saved.job_ids[0]

        res = await mcp.get_prompt(
            "create_match_report",
            {"resume_filename": "alex.pdf", "job_id": str(db_job_id)},
        )
        text = _prompt_text(res)
        assert "Alex Rivera" in text
        assert f"jobs://saved/{db_job_id}" in text
        assert full_desc in text
        assert "Met / Partial / Missing" in text
        assert "No-Fabrication" in text
        assert "Never fabricate" in text
        for section in (
            "Overall Match Score / Tier & Executive Verdict",
            "Requirements Checklist Table",
            "Top Strengths to Highlight",
            "Skill / Experience Gaps & Mitigation",
            "Grounded Resume Tailoring Tips",
            "Likely Interview Questions & Talking Points",
        ):
            assert section in text
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("resume_filename", "job_id", "expected_snippets"),
    [
        ("missing.pdf", "1", ["missing.pdf", "alex.pdf"]),
        ("alex.pdf", "999", ["999", "not found", "Saved Role"]),
        ("alex.pdf", "not-an-int", ["positive integer", "Saved Role"]),
        ("missing.pdf", "999", ["missing.pdf", "alex.pdf", "999", "Saved Role"]),
    ],
)
async def test_match_report_missing_or_invalid_inputs_return_graceful_guidance(
    tmp_path: Path,
    resume_filename: str,
    job_id: str,
    expected_snippets: list[str],
) -> None:
    """Verify `create_match_report` returns actionable recovery guidance for missing resume/job."""
    mcp, repo, resume_service, engine = await _build_prompt_server(tmp_path)
    try:
        _create_sample_pdf(resume_service.resume_dir / "alex.pdf", ["Alex Rivera", "Python"])
        await repo.save_search_session(
            filters=SearchFilters(query="Saved Role"),
            source="jsearch",
            jobs=[_make_job("s-1", "Saved Role", "Acme", "Full description")],
        )

        res = await mcp.get_prompt(
            "create_match_report",
            {"resume_filename": resume_filename, "job_id": job_id},
        )
        text = _prompt_text(res)
        for snippet in expected_snippets:
            assert snippet.lower() in text.lower()
    finally:
        await engine.dispose()
