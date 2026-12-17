"""MCP prompt registration for `personalized_job_recommender`."""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.prompts.base import UserMessage
from pydantic import Field

from job_search_server.prompts._helpers import (
    RepositoryProvider,
    ResumeServiceProvider,
    clean_optional_str,
    format_available_resumes_json,
    format_sessions_list_json,
    load_resume_markdown,
    parse_top_n,
    resolve_repository,
    resolve_resume_service,
    resolve_session_detail,
)


def _recommender_sections(top_n: int) -> str:
    """Return the required 4-section output instructions parameterized by `top_n`."""
    return (
        "Structure your response using these exact 4 sections:\n"
        "1. **Candidate Profile Snapshot** — Summarize the candidate's core technical stack, "
        "seniority level, domain strengths, and notable achievements grounded strictly in the resume.\n"
        f"2. **Top {top_n} Ranked Recommendations** — Rank up to {top_n} best-fit roles from the "
        "session. For each role include: **Fit Rating**, **Why It Fits** (citing concrete resume "
        "evidence), **Key Gaps / Trade-offs**, **Location & Salary Check** (against any user "
        "preferences; note if salary is undisclosed), and **Apply URL** (plus the saved DB `id`).\n"
        "3. **Stretch Opportunities** — Highlight 1–3 roles in the session that are slightly above "
        "or adjacent to the candidate's background and explain what makes them worthwhile stretches.\n"
        "4. **Suggested Next `search_jobs` Queries** — Propose 3–5 concrete follow-up `search_jobs` "
        "parameter combinations (`query`, `location`, `remote_only`, `employment_types`) tailored "
        "to this candidate's profile and preferences."
    )


def register_recommender_prompt(
    mcp: MCPServer[Any],
    *,
    repository: RepositoryProvider | None = None,
    resume_service: ResumeServiceProvider | None = None,
) -> None:
    """Register the `personalized_job_recommender` MCP prompt on `mcp`."""

    @mcp.prompt(
        name="personalized_job_recommender",
        title="Personalized Job Recommender",
        description=(
            "Match a local PDF resume against jobs from a saved search session (`session_id` "
            "or `'latest'`) to produce ranked job recommendations, stretch roles, and follow-up "
            "`search_jobs` query ideas."
        ),
    )
    async def personalized_job_recommender(
        resume_filename: Annotated[
            str,
            Field(description="Required `.pdf` filename from `resumes://list` (e.g., `alex.pdf`)."),
        ],
        ctx: Context[Any, Any],
        session_id: Annotated[
            str | None,
            Field(
                description=(
                    "Optional saved search session ID to recommend from (supports `'latest'`). "
                    "When omitted, lists saved sessions and asks which one to use."
                )
            ),
        ] = None,
        top_n: Annotated[
            str,
            Field(description="Number of top recommendations to return (default: `'5'`)."),
        ] = "5",
        preferences: Annotated[
            str | None,
            Field(
                description=(
                    "Optional candidate preferences (e.g., remote-only, minimum compensation, "
                    "preferred industries or company stage)."
                )
            ),
        ] = None,
    ) -> list[UserMessage]:
        repo = resolve_repository(repository, ctx)
        resumes = resolve_resume_service(resume_service, ctx)

        resolved_top_n = parse_top_n(top_n, default=5)
        cleaned_session_id = clean_optional_str(session_id)
        cleaned_preferences = clean_optional_str(preferences)

        # Always attempt to load and direct-embed the requested resume Markdown first.
        resume_md, resume_err = await load_resume_markdown(resumes, resume_filename)
        if resume_err is not None or resume_md is None:
            available_resumes_json = await format_available_resumes_json(resumes)
            return [
                UserMessage(
                    f"I requested **Personalized Job Recommendations** using resume "
                    f"`{resume_filename}`, but the resume could not be loaded:\n\n"
                    f"**Error:** {resume_err}\n\n"
                    f"Available resumes (`resumes://list`):\n"
                    f"```json\n{available_resumes_json}\n```\n\n"
                    "Please explain the issue clearly and ask me to select a valid `.pdf` resume "
                    "filename from the list above (or verify `RESUME_DIR` if none are listed)."
                )
            ]

        pref_block = (
            f"\n### Candidate Preferences\n{cleaned_preferences}\n"
            if cleaned_preferences
            else ""
        )
        sections_block = _recommender_sections(resolved_top_n)

        # Branch 1: `session_id` supplied (including "latest") -> embed resume + session jobs.
        if cleaned_session_id is not None:
            detail, session_err = await resolve_session_detail(
                repo,
                cleaned_session_id,
                include_full_descriptions=True,
            )
            if session_err is not None or detail is None:
                sessions = await repo.list_sessions()
                sessions_json = format_sessions_list_json(sessions)
                return [
                    UserMessage(
                        f"I requested **Personalized Job Recommendations** using resume "
                        f"`{resume_filename}` and `session_id={cleaned_session_id}`, but the "
                        f"search session could not be loaded:\n\n"
                        f"**Error:** {session_err}\n"
                        f"{pref_block}\n"
                        f"### Candidate Resume (`resumes://{resume_filename.strip()}`)\n"
                        f"```markdown\n{resume_md}\n```\n\n"
                        f"### Available Saved Search Sessions (`jobs://sessions`)\n"
                        f"```json\n{sessions_json}\n```\n\n"
                        "Please explain why the requested session could not be loaded and ask me "
                        "which available saved session above I want to recommend from (or offer "
                        "to run `search_jobs` + `save_jobs` if no sessions exist yet)."
                    )
                ]

            session_json = detail.model_dump_json(indent=2)
            return [
                UserMessage(
                    f"Generate **Personalized Job Recommendations** (top **{resolved_top_n}**) "
                    f"matching the embedded resume (`resumes://{resume_filename.strip()}`) "
                    f"against saved search session **#{detail.id}** (query: `{detail.query}`, "
                    f"jobs: {detail.job_count}).\n"
                    f"{pref_block}\n"
                    "Ground every fit rationale and gap strictly in the resume and job descriptions "
                    "below. Do not invent skills, experience, or undisclosed salary numbers.\n\n"
                    f"### Candidate Resume (`resumes://{resume_filename.strip()}`)\n"
                    f"```markdown\n{resume_md}\n```\n\n"
                    f"### Saved Search Session #{detail.id} (`jobs://sessions/{detail.id}/full`)\n"
                    f"```json\n{session_json}\n```\n\n"
                    f"{sections_block}"
                )
            ]

        # Branch 2: `session_id` omitted -> embed resume + lightweight `jobs://sessions` list.
        sessions = await repo.list_sessions()
        sessions_json = format_sessions_list_json(sessions)
        return [
            UserMessage(
                f"I want **Personalized Job Recommendations** (top **{resolved_top_n}**) based on "
                f"my resume (`resumes://{resume_filename.strip()}`), but I haven't picked a saved "
                f"search session yet.\n"
                f"{pref_block}\n"
                f"### Candidate Resume (`resumes://{resume_filename.strip()}`)\n"
                f"```markdown\n{resume_md}\n```\n\n"
                f"### Available Saved Search Sessions (`jobs://sessions`)\n"
                f"```json\n{sessions_json}\n```\n\n"
                "Please briefly acknowledge my profile and list the saved search sessions above "
                "(noting that I can pick any session ID or `'latest'`), and ask which saved "
                "session I would like recommendations from. If no sessions are saved yet, suggest "
                "running `search_jobs` and `save_jobs` first.\n\n"
                "Once I select a session, read `jobs://sessions/{session_id}/full` and respond "
                "using these sections:\n\n"
                f"{sections_block}"
            )
        ]
