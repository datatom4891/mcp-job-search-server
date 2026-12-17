"""End-to-end integration tests for `job_search_server.server` wiring, lifespan, and stdio safety."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pymupdf
import respx
from mcp.client import Client
from pydantic import SecretStr

from job_search_server.config import AppSettings
from job_search_server.server import create_server

SEARCH_URL = "https://jsearch.p.rapidapi.com/search-v2"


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


def _jsearch_item(job_id: str, title: str, company: str, description: str) -> dict[str, Any]:
    """Build a mocked raw JSearch result dict."""
    return {
        "job_id": job_id,
        "job_title": title,
        "employer_name": company,
        "job_location": "Austin, TX",
        "job_is_remote": True,
        "job_employment_type": "FULLTIME",
        "job_min_salary": 150000.0,
        "job_max_salary": 195000.0,
        "job_salary_currency": "USD",
        "job_salary_period": "YEAR",
        "job_description": description,
        "job_apply_link": f"https://example.com/jobs/{job_id}",
        "job_publisher": "LinkedIn",
        "job_posted_at_datetime_utc": "2026-12-01T12:00:00Z",
    }


@respx.mock
async def test_full_server_end_to_end_over_mcp_client(tmp_path: Path) -> None:
    """Exercise all tools, resources, prompts, and lifespan wiring via `mcp.client.Client`."""
    resume_dir = tmp_path / "resumes"
    resume_dir.mkdir()
    _create_sample_pdf(
        resume_dir / "alex.pdf",
        [
            "Alex Rivera",
            "Senior Python & MCP Systems Engineer",
            "Skills: Python, SQLAlchemy, FastMCP, httpx, Docker",
        ],
    )
    db_path = tmp_path / "db" / "jobs.db"

    long_desc = (
        "Staff Python MCP role building local developer tooling and async SQLite backends. "
        + ("Detailed architectural requirements and ownership scope. " * 20)
    ).strip()

    respx.get(SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "OK",
                "data": [
                    _jsearch_item("ext-100", "Staff Python Engineer", "Acme AI", long_desc),
                    _jsearch_item("ext-200", "Platform Engineer", "Beta Cloud", "Platform role."),
                ],
            },
        )
    )

    settings = AppSettings(
        rapidapi_key=SecretStr("test-rapidapi-key"),
        resume_dir=resume_dir,
        job_db_path=db_path,
        log_level="INFO",
    )
    server = create_server(settings=settings)

    async with Client(server) as client:
        # SQLite database file should be initialized automatically on lifespan startup.
        assert db_path.exists()

        # 1. Verify full discovery surface (8 tools, 3 static resources, 4 templates, 3 prompts).
        tools = await client.list_tools()
        assert {t.name for t in tools.tools} == {
            "search_jobs",
            "save_jobs",
            "list_resumes",
            "read_resume",
            "list_sessions",
            "get_session",
            "list_saved_jobs",
            "get_saved_job",
        }

        resources = await client.list_resources()
        assert {str(r.uri) for r in resources.resources} == {
            "resumes://list",
            "jobs://sessions",
            "jobs://saved",
        }

        templates = await client.list_resource_templates()
        assert {t.uri_template for t in templates.resource_templates} == {
            "resumes://{filename}",
            "jobs://sessions/{session_id}",
            "jobs://sessions/{session_id}/full",
            "jobs://saved/{job_id}",
        }

        prompts = await client.list_prompts()
        assert {p.name for p in prompts.prompts} == {
            "job_market_analysis",
            "personalized_job_recommender",
            "create_match_report",
        }

        # 2. Run `search_jobs` -> concise summaries + search_id, nothing auto-saved yet.
        search_res = await client.call_tool(
            "search_jobs",
            {"query": "Python Engineer", "location": "Austin, TX", "remote_only": True},
        )
        assert not search_res.is_error
        search_data = search_res.structured_content
        assert search_data is not None
        assert search_data["total_results"] == 2
        assert len(search_data["jobs"][0]["description_snippet"]) <= 300

        sessions_before = json.loads(
            (await client.read_resource("jobs://sessions")).contents[0].text
        )
        assert sessions_before["count"] == 0

        # 3. Run `save_jobs` for one chosen job -> persists full description in SQLite.
        save_res = await client.call_tool(
            "save_jobs",
            {
                "search_id": search_data["search_id"],
                "job_ids": ["ext-100"],
                "notes": "Top pick from E2E test",
            },
        )
        assert not save_res.is_error
        saved = save_res.structured_content
        assert saved is not None
        session_id = saved["session_id"]
        job_id = saved["job_ids"][0]
        assert saved["saved_count"] == 1

        # 4. Read all 7 resources (resumes:// and jobs://).
        resumes_list = json.loads((await client.read_resource("resumes://list")).contents[0].text)
        assert resumes_list["count"] == 1
        assert resumes_list["resumes"][0]["filename"] == "alex.pdf"

        resume_md = (await client.read_resource("resumes://alex.pdf")).contents[0].text
        assert "Alex Rivera" in resume_md

        sessions_after = json.loads(
            (await client.read_resource("jobs://sessions")).contents[0].text
        )
        assert sessions_after["count"] == 1
        assert sessions_after["sessions"][0]["id"] == session_id

        session_summary = json.loads(
            (await client.read_resource(f"jobs://sessions/{session_id}")).contents[0].text
        )
        assert "description_snippet" in session_summary["jobs"][0]
        assert "description" not in session_summary["jobs"][0]

        session_full = json.loads(
            (await client.read_resource(f"jobs://sessions/{session_id}/full")).contents[0].text
        )
        assert session_full["jobs"][0]["description"] == long_desc

        saved_list = json.loads((await client.read_resource("jobs://saved")).contents[0].text)
        assert saved_list["count"] == 1
        assert "description_snippet" in saved_list["jobs"][0]

        saved_detail = json.loads(
            (await client.read_resource(f"jobs://saved/{job_id}")).contents[0].text
        )
        assert saved_detail["description"] == long_desc
        assert saved_detail["session_ids"] == [session_id]

        # 4b. Verify read-only mirror tools over live lifespan context.
        resumes_tool = (await client.call_tool("list_resumes", {})).structured_content
        assert resumes_tool is not None
        assert resumes_tool["count"] == 1

        read_resume_tool = (
            await client.call_tool("read_resume", {"filename": "alex.pdf"})
        ).structured_content
        assert read_resume_tool is not None
        assert "Alex Rivera" in read_resume_tool["markdown"]

        session_tool = (
            await client.call_tool(
                "get_session",
                {"session_id": "latest", "include_full_descriptions": True},
            )
        ).structured_content
        assert session_tool is not None
        assert session_tool["jobs"][0]["description"] == long_desc

        job_tool = (await client.call_tool("get_saved_job", {"job_id": job_id})).structured_content
        assert job_tool is not None
        assert job_tool["session_ids"] == [session_id]

        # 5. Render all 3 prompts (with supplied and omitted optional args).
        market_latest = await client.get_prompt("job_market_analysis", {"session_id": "latest"})
        assert long_desc in market_latest.messages[0].content.text

        market_omitted = await client.get_prompt("job_market_analysis", {})
        assert "jobs://sessions" in market_omitted.messages[0].content.text

        rec_latest = await client.get_prompt(
            "personalized_job_recommender",
            {"resume_filename": "alex.pdf", "session_id": "latest"},
        )
        assert "Alex Rivera" in rec_latest.messages[0].content.text
        assert "Acme AI" in rec_latest.messages[0].content.text

        rec_omitted = await client.get_prompt(
            "personalized_job_recommender",
            {"resume_filename": "alex.pdf"},
        )
        assert "which saved session" in rec_omitted.messages[0].content.text.lower()

        match_res = await client.get_prompt(
            "create_match_report",
            {"resume_filename": "alex.pdf", "job_id": str(job_id)},
        )
        assert "Alex Rivera" in match_res.messages[0].content.text
        assert long_desc in match_res.messages[0].content.text
        assert "Never fabricate" in match_res.messages[0].content.text


def test_server_import_and_execution_emits_zero_stdout(tmp_path: Path) -> None:
    """Verify server import, lifespan startup, tool/resource execution, and shutdown emit zero stdout."""
    resume_dir = tmp_path / "resumes"
    resume_dir.mkdir()
    _create_sample_pdf(resume_dir / "stdio_test.pdf", ["Casey Morgan", "Backend Engineer"])
    db_path = tmp_path / "stdio_jobs.db"

    project_root = Path(__file__).resolve().parents[1]
    site_packages = project_root / ".venv" / "Lib" / "site-packages"
    src_dir = project_root / "src"

    script = (
        "import asyncio, site, sys\n"
        f"site.addsitedir({str(site_packages)!r})\n"
        f"sys.path.insert(0, {str(src_dir)!r})\n"
        "from pathlib import Path\n"
        "from mcp.client import Client\n"
        "from job_search_server.config import AppSettings\n"
        "from job_search_server.server import create_server\n"
        "async def run():\n"
        f"    settings = AppSettings(resume_dir=Path({str(resume_dir)!r}), job_db_path=Path({str(db_path)!r}), log_level='DEBUG')\n"
        "    server = create_server(settings=settings)\n"
        "    async with Client(server) as client:\n"
        "        await client.list_tools()\n"
        "        await client.read_resource('resumes://list')\n"
        "        await client.read_resource('resumes://stdio_test.pdf')\n"
        "        await client.read_resource('jobs://sessions')\n"
        "        await client.get_prompt('job_market_analysis', {})\n"
        "asyncio.run(run())\n"
    )

    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0, f"Subprocess failed:\n{proc.stderr}"
    assert proc.stdout == ""
    assert "Starting job-search-server" in proc.stderr
    assert "Shutdown complete." in proc.stderr
