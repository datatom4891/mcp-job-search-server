"""MCP prompt registration for `job_market_analysis`."""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.prompts.base import UserMessage
from pydantic import Field

from job_search_server.prompts._helpers import (
    RepositoryProvider,
    clean_optional_str,
    format_sessions_list_json,
    parse_bool_flag,
    resolve_repository,
    resolve_session_detail,
)

MARKET_ANALYSIS_SECTIONS = """\
Structure your report using these exact 6 sections:
1. **Market Overview & Sample Size** — State the exact number of job postings analyzed, search criteria/date context, and any sample-size caveats.
2. **Top Technical & Domain Skills** — Separate **Must-Have** skills (appearing across most postings) from **Nice-to-Have / Differentiating** skills, with frequency counts or relative prevalence.
3. **Seniority & Experience Expectations** — Summarize target levels, years-of-experience ranges, leadership/ownership expectations, and degree/certification patterns.
4. **Compensation Trends** — Report disclosed salary ranges, medians/clusters, currency/period, and disclosure rate. Never fabricate or extrapolate missing salary figures.
5. **Work Arrangement Split & Notable Employers** — Break down remote vs. hybrid vs. onsite prevalence and highlight notable or recurring hiring employers.
6. **Key Takeaways & Positioning Advice** — Provide concrete, actionable advice on how a candidate should position their resume, portfolio, and search strategy for this market."""


def register_market_analysis_prompt(
    mcp: MCPServer[Any],
    *,
    repository: RepositoryProvider | None = None,
) -> None:
    """Register the `job_market_analysis` MCP prompt on `mcp`."""

    @mcp.prompt(
        name="job_market_analysis",
        title="Job Market Analysis",
        description=(
            "Analyze hiring trends, skills, seniority, compensation, and remote/onsite splits "
            "either for a saved search session (`session_id` or `'latest'`) or for a target "
            "`role` + `location`/remote market."
        ),
    )
    async def job_market_analysis(
        ctx: Context[Any, Any],
        session_id: Annotated[
            str | None,
            Field(
                description=(
                    "Optional saved search session ID to analyze (supports `'latest'`). "
                    "When provided, embeds full job descriptions from `jobs://sessions/{id}/full`."
                )
            ),
        ] = None,
        role: Annotated[
            str | None,
            Field(description="Optional target role or job title for a live market analysis."),
        ] = None,
        location: Annotated[
            str | None,
            Field(description="Optional target city, region, or `'remote'`."),
        ] = None,
        remote_only: Annotated[
            bool | str | None,
            Field(description="Optional flag (`true`/`false`) restricting analysis to remote roles."),
        ] = None,
    ) -> list[UserMessage]:
        repo = resolve_repository(repository, ctx)
        cleaned_session_id = clean_optional_str(session_id)
        cleaned_role = clean_optional_str(role)
        cleaned_location = clean_optional_str(location)
        parsed_remote = parse_bool_flag(remote_only)

        # Treat location="remote" as enabling remote_only when remote_only wasn't explicitly false.
        if cleaned_location and cleaned_location.lower() == "remote" and parsed_remote is None:
            parsed_remote = True

        # Branch 1: Explicit `session_id` (including "latest") -> embed full session directly.
        if cleaned_session_id is not None:
            detail, err = await resolve_session_detail(
                repo,
                cleaned_session_id,
                include_full_descriptions=True,
            )
            if err is not None or detail is None:
                sessions = await repo.list_sessions()
                sessions_json = format_sessions_list_json(sessions)
                return [
                    UserMessage(
                        f"I requested a Job Market Analysis for `session_id={cleaned_session_id}`, "
                        f"but the session could not be loaded:\n\n"
                        f"**Error:** {err}\n\n"
                        f"Here are the currently saved search sessions (`jobs://sessions`):\n"
                        f"```json\n{sessions_json}\n```\n\n"
                        "Please explain the issue clearly and ask whether I want to:\n"
                        "1. Analyze one of the available saved sessions above (by ID or `latest`), or\n"
                        "2. Analyze a specific role + location (or remote-only) by running `search_jobs`."
                    )
                ]

            full_session_json = detail.model_dump_json(indent=2)
            return [
                UserMessage(
                    f"Perform a comprehensive **Job Market Analysis** for saved search session "
                    f"**#{detail.id}** (query: `{detail.query}`, location: `{detail.location or 'any'}`,"
                    f" jobs saved: {detail.job_count}).\n\n"
                    f"The complete session payload (`jobs://sessions/{detail.id}/full`) is embedded "
                    f"below. Base every finding strictly on the embedded postings without inventing "
                    f"data.\n\n"
                    f"```json\n{full_session_json}\n```\n\n"
                    f"{MARKET_ANALYSIS_SECTIONS}"
                )
            ]

        # Fetch lightweight saved sessions list for both the role-based and clarification branches.
        sessions = await repo.list_sessions()
        sessions_json = format_sessions_list_json(sessions)

        # Branch 2: `role` supplied (with optional `location` / `remote_only`).
        if cleaned_role is not None:
            search_location = (
                None
                if (cleaned_location and cleaned_location.lower() == "remote")
                else cleaned_location
            )
            remote_label = (
                "true" if parsed_remote is True else ("false" if parsed_remote is False else "not specified")
            )
            return [
                UserMessage(
                    "Perform a comprehensive **Job Market Analysis** for the following target scope:\n"
                    f"- **Role:** `{cleaned_role}`\n"
                    f"- **Location:** `{search_location or ('remote' if parsed_remote else 'any')}`\n"
                    f"- **Remote only:** `{remote_label}`\n\n"
                    "### Data Collection Instructions\n"
                    "1. First check the lightweight list of existing saved sessions (`jobs://sessions`) "
                    "below. If one clearly matches this exact role and location/remote scope, you may "
                    "confirm with me whether to analyze that saved session (by reading "
                    "`jobs://sessions/{id}/full`) or run a fresh search.\n"
                    "2. Otherwise, call the `search_jobs` tool for this role, location, and "
                    "`remote_only` setting (consider `num_pages=2` or `3` for a stronger sample size). "
                    "Do not call `save_jobs` unless I ask you to save the postings.\n"
                    "3. Analyze the retrieved listings and present the report strictly grounded in "
                    "the results.\n\n"
                    f"Existing saved sessions (`jobs://sessions`):\n"
                    f"```json\n{sessions_json}\n```\n\n"
                    f"{MARKET_ANALYSIS_SECTIONS}"
                )
            ]

        # Branch 3: Neither `session_id` nor `role` supplied -> ask user to pick scope.
        extra_hints: list[str] = []
        if cleaned_location:
            extra_hints.append(f"location=`{cleaned_location}`")
        if parsed_remote is not None:
            extra_hints.append(f"remote_only=`{str(parsed_remote).lower()}`")
        hint_note = (
            f"Note: the user also mentioned {', '.join(extra_hints)}.\n\n"
            if extra_hints
            else ""
        )

        return [
            UserMessage(
                "I want to run a **Job Market Analysis**, but I haven't specified whether to "
                "analyze a saved search session or a specific target role yet.\n\n"
                f"{hint_note}"
                f"Here is the lightweight list of saved search sessions (`jobs://sessions`):\n"
                f"```json\n{sessions_json}\n```\n\n"
                "Before running any searches or producing the report, briefly summarize the saved "
                "sessions above (if any) and ask me to clarify whether I want to:\n"
                "1. Analyze one of these saved search sessions (by `session_id` or `'latest'`), or\n"
                "2. Run a live market snapshot for a specific **role + location (or remote-only)** "
                "using `search_jobs`.\n\n"
                "Once I confirm the scope, produce the analysis using these sections:\n\n"
                f"{MARKET_ANALYSIS_SECTIONS}"
            )
        ]
