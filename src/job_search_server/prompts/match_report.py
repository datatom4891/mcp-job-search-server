"""MCP prompt registration for `create_match_report`."""

from __future__ import annotations

import json
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.prompts.base import UserMessage
from pydantic import Field

from job_search_server.prompts._helpers import (
    RepositoryProvider,
    ResumeServiceProvider,
    format_available_resumes_json,
    load_resume_markdown,
    parse_positive_int,
    resolve_repository,
    resolve_resume_service,
)

MATCH_REPORT_SECTIONS = """\
Structure the match report using these exact 6 sections:
1. **Overall Match Score / Tier & Executive Verdict** — Provide a clear match score (0–100) and tier (e.g., Strong Match / Good Match / Partial Match / Stretch) followed by a concise 2–3 sentence verdict explaining the bottom-line fit.
2. **Requirements Checklist Table** — Create a Markdown table with columns `Requirement` | `Met / Partial / Missing` | `Evidence from Resume`, covering every key technical, domain, seniority, and qualification requirement from the job posting.
3. **Top Strengths to Highlight** — Identify the strongest 3–5 alignments between the resume and the role, referencing specific projects, roles, or skills from the resume.
4. **Skill / Experience Gaps & Mitigation** — List every missing or partially met requirement honestly and provide realistic ways to address or mitigate each gap (transferable experience, framing, prep work, or clarifying questions).
5. **Grounded Resume Tailoring Tips (Strict No-Fabrication Rule)** — Suggest concrete wording, ordering, and emphasis improvements tailored to this role. **STRICT RULE:** Never fabricate, exaggerate, or invent skills, tools, job titles, metrics, certifications, or experience not already supported by the embedded resume. Every edit must stay 100% truthful to the candidate's actual background.
6. **Likely Interview Questions & Talking Points** — Provide 5–7 role-specific technical and behavioral interview questions (targeting both core strengths and gap areas) paired with grounded talking points drawn from the candidate's resume."""


def register_match_report_prompt(
    mcp: MCPServer[Any],
    *,
    repository: RepositoryProvider | None = None,
    resume_service: ResumeServiceProvider | None = None,
) -> None:
    """Register the `create_match_report` MCP prompt on `mcp`."""

    @mcp.prompt(
        name="create_match_report",
        title="Resume-to-Job Match Report",
        description=(
            "Produce a detailed, grounded 6-section match report comparing a local PDF resume "
            "(`resume_filename`) against a saved job posting (`job_id`), including a requirements "
            "checklist, gap mitigation, strict no-fabrication tailoring tips, and interview prep."
        ),
    )
    async def create_match_report(
        resume_filename: Annotated[
            str,
            Field(description="Required `.pdf` filename from `resumes://list` (e.g., `alex.pdf`)."),
        ],
        job_id: Annotated[
            str,
            Field(description="Required numeric saved job ID from `jobs://saved` (e.g., `'1'`)."),
        ],
        ctx: Context[Any, Any],
    ) -> list[UserMessage]:
        repo = resolve_repository(repository, ctx)
        resumes = resolve_resume_service(resume_service, ctx)

        # Load both inputs so we can report clear guidance if either or both are invalid/missing.
        resume_md, resume_err = await load_resume_markdown(resumes, resume_filename)

        parsed_job_id, job_parse_err = parse_positive_int(job_id, field_name="job_id")
        job_record = None
        job_err = job_parse_err
        if parsed_job_id is not None:
            job_record = await repo.get_job(parsed_job_id)
            if job_record is None:
                job_err = (
                    f"Saved job `{parsed_job_id}` was not found in the database. "
                    "Read `jobs://saved` to see available saved job IDs."
                )

        if resume_err is not None or job_err is not None or resume_md is None or job_record is None:
            error_lines: list[str] = []
            context_blocks: list[str] = []

            if resume_err is not None:
                error_lines.append(f"- **Resume (`{resume_filename}`):** {resume_err}")
                available_resumes_json = await format_available_resumes_json(resumes)
                context_blocks.append(
                    f"Available resumes (`resumes://list`):\n```json\n{available_resumes_json}\n```"
                )

            if job_err is not None:
                error_lines.append(f"- **Job (`{job_id}`):** {job_err}")
                saved_jobs = await repo.list_saved_jobs(limit=20)
                saved_jobs_json = json.dumps(
                    {
                        "count": len(saved_jobs),
                        "jobs": [item.model_dump(mode="json") for item in saved_jobs],
                    },
                    indent=2,
                )
                context_blocks.append(
                    f"Available saved jobs (`jobs://saved`):\n```json\n{saved_jobs_json}\n```"
                )

            errors_text = "\n".join(error_lines)
            context_text = "\n\n".join(context_blocks)
            return [
                UserMessage(
                    "I requested a **Resume-to-Job Match Report**, but one or more required "
                    "inputs could not be loaded:\n\n"
                    f"{errors_text}\n\n"
                    f"{context_text}\n\n"
                    "Please explain clearly what was missing or invalid and help me pick valid "
                    "`resume_filename` and `job_id` values from the options above (or suggest "
                    "running `search_jobs` + `save_jobs` if no jobs are saved yet)."
                )
            ]

        job_json = job_record.model_dump_json(indent=2)
        return [
            UserMessage(
                f"Create a thorough, grounded **Resume-to-Job Match Report** comparing resume "
                f"`{resume_filename.strip()}` against saved job **#{job_record.id}** "
                f"(`{job_record.title}` at `{job_record.company}`).\n\n"
                "Base every claim strictly on the embedded resume Markdown and full saved job "
                "record below. Do not invent qualifications, experience, or missing job details.\n\n"
                f"### Candidate Resume (`resumes://{resume_filename.strip()}`)\n"
                f"```markdown\n{resume_md}\n```\n\n"
                f"### Saved Job Record (`jobs://saved/{job_record.id}`)\n"
                f"```json\n{job_json}\n```\n\n"
                f"{MATCH_REPORT_SECTIONS}"
            )
        ]
