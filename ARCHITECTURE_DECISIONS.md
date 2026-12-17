# Architecture Decision Tracker — Job Search MCP Server

This document tracks all architectural decisions for the local Job Search MCP Server built in Python with `uv` for Claude Desktop.

- `[x]` Decided
- `[ ]` Open / Needs Decision

---

## 1. Core Stack & Runtime

- [x] **Language & Package Manager:** Python managed with `uv` (`pyproject.toml` + `uv.lock`).
- [x] **Target MCP Client:** Claude Desktop.
- [x] **MCP Transport:** `stdio` (standard for local Claude Desktop MCP servers; all logs must go to `stderr`, never `stdout`).
- [x] **Python Version:** `>=3.11`.
- [x] **MCP SDK Style:** Official `mcp` Python SDK (`mcp>=2.3.0`) using `MCPServer` (the SDK 2.x successor to `FastMCP`, retaining the `@mcp.tool`, `@mcp.resource`, and `@mcp.prompt` decorator API).

---

## 2. Job Search Integration (`search_jobs` Tool)

- [x] **Job Search Platform:** RapidAPI (for initial version).
- [x] **Search + Save Flow:** `search_jobs` only fetches and returns results; the user explicitly decides which jobs to save via `save_jobs`.
- [x] **Specific RapidAPI Provider / API:** **JSearch** (via RapidAPI, `jsearch.p.rapidapi.com`, using the `/search-v2` endpoint and supporting both v2 `data.jobs` and legacy list `data` response envelopes).
- [x] **HTTP Client & Resilience:** `httpx.AsyncClient` with `5s` connect / `20s` read timeout; max 2 retries with exponential backoff (`1s`, `2s`) on transient network/timeout/`5xx` errors; no retry on `4xx`, returning clear error messages (including upstream JSON details when present) to Claude on `401`/`403`/`429`/other `4xx`.
- [x] **Search Tool Parameters & Limits:** Expose `query`, optional `location`, `country` (default `"us"`), `date_posted` (`all`/`today`/`3days`/`week`/`month`), `remote_only`, `employment_types`, `page` (default `1`), and `num_pages` (capped at `1–3`). Use an **ephemeral server-side search cache** keyed by temporary `search_id`: `search_jobs` returns concise summaries (ID, title, company, location, salary, snippet, URL) to Claude, and `save_jobs(search_id, job_ids=[...])` persists the full descriptions and search metadata from cache.
- [x] **Provider Abstraction:** Define a lightweight `JobSearchProvider` Python `Protocol` with `JSearchProvider` as the initial implementation so swapping or adding providers later is isolated to one module.

---

## 3. Database & Persistence (`save_jobs` Tool + DB Resource)

- [x] **Database Granularity:** **Search sessions** (grouping saved jobs under a recorded search session with its query, filters, and timestamp).
- [x] **Database Engine & Driver:** Local **SQLite** using **SQLAlchemy 2.0** (async ORM with `aiosqlite` driver, `sqlite+aiosqlite:///...`).
- [x] **Database Schema Design:** 3-table many-to-many schema using 2 SQLAlchemy ORM models (`SearchSession`, `Job`) + 1 association table (`session_jobs`):
  - `search_sessions`: `id`, `query`, `location`, `filters_json`, `source`, `notes`, `created_at`.
  - `jobs`: `id`, `source`, `external_id`, `title`, `company`, `location`, `is_remote`, `employment_type`, `salary_min`, `salary_max`, `salary_currency`, `salary_period`, `description`, `apply_url`, `publisher`, `posted_at`, `created_at`, `updated_at`.
  - `session_jobs`: composite PK `(session_id, job_id)` + `saved_at`.
- [x] **Deduplication Strategy:** Unique constraint on `(source, external_id)` (fallback to `apply_url` if `external_id` is absent). On conflict, **upsert** mutable fields (e.g., `description`, salary, `updated_at`) and link the job to the current session in `session_jobs`.
- [x] **Database File Path & Schema Initialization:** Configurable via `JOB_DB_PATH` environment variable (default `data/sqlite_db/jobs.db`, anchored to project root), auto-creating parent directories and initializing tables via `Base.metadata.create_all` on server startup with `PRAGMA foreign_keys = ON`, SQLite `WAL` mode, and `PRAGMA busy_timeout = 5000` enabled.

---

## 4. Resume Folder & PDF Parsing (Resume Resource)

- [x] **Folder Structure:** Single flat local folder containing PDF resumes.
- [x] **Representation Format:** Structured Markdown with clear sections (e.g., Summary, Experience, Skills, Education, Projects).
- [x] **PDF-to-Markdown Library:** **`pymupdf4llm`** (built on `PyMuPDF`) for fast, layout-aware PDF → structured Markdown conversion. (Kept behind a small parser helper so `.docx` support via `mammoth` + `markdownify` can be added easily later if needed.)
- [x] **Caching Strategy:** In-memory cache keyed by `(filename, mtime)` so PDFs are parsed once and automatically refreshed whenever a file is modified on disk.
- [x] **Path Security:** Strictly resolve requested filenames against `RESUME_DIR`, reject any path traversal (`..`, path separators, or symlinks escaping `RESUME_DIR`), and allow `.pdf` files only (case-insensitive).

---

## 5. MCP Resources Design

- [x] **Resume Resource URIs:**
  - `resumes://list` (`application/json`) — lists available `.pdf` filenames in `RESUME_DIR` with `filename`, `last_modified`, `size_bytes`, and resource URI.
  - `resumes://{filename}` (`text/markdown`) — returns the structured Markdown content of a single resume.
- [x] **Database Resource URIs:**
  - `jobs://sessions` (`application/json`) — lists all saved search sessions (`id`, `query`, `location`, `filters`, `created_at`, `job_count`).
  - `jobs://sessions/{session_id}` (`application/json`) — returns session metadata and concise job summaries for that session.
  - `jobs://sessions/{session_id}/full` (`application/json`) — returns session jobs with full descriptions (for deep analysis workflows like Job Market Analysis).
  - `jobs://saved` (`application/json`) — lists all unique saved jobs across sessions (newest first, concise summaries).
  - `jobs://saved/{job_id}` (`application/json`) — returns full details (including complete description, salary, publisher, apply URL) for a single saved job.
- [x] **Context Window Management:** Tiered detail — list/session resources (`jobs://sessions`, `jobs://sessions/{session_id}`, `jobs://saved`) return concise summaries (ID, title, company, location, salary, remote flag, URL, ~300-char snippet), while detail resources (`jobs://saved/{job_id}`, `jobs://sessions/{session_id}/full`) return full descriptions on demand.
- [x] **Read-Only Tool Mirror for Claude Desktop Chat Ergonomics:** Because Claude Desktop treats MCP resources as user-attached (`+` menu) and does not let the model fetch resource templates directly in chat, also expose thin read-only MCP tools (`readOnlyHint=True`) delegating to the same services/repository: `list_resumes`, `read_resume`, `list_sessions`, `get_session` (tiered via `include_full_descriptions: bool = False`, supporting `"latest"`), `list_saved_jobs`, and `get_saved_job`.

---

## 6. MCP Prompts Design

- [x] **Prompt 1 — Job Market Analysis (`job_market_analysis`):**
  - **Arguments:** `session_id` *(optional; also supports `"latest"`)*, `role` *(optional)*, `location` *(optional; supports `"remote"`)*, `remote_only` *(optional)*.
  - **Scope Resolution Flow:** Claude first determines whether the analysis is for a **saved search session** or a **particular role in a specific location (or remote)**:
    - If `session_id` is supplied → analyzes that saved session (`jobs://sessions/{session_id}/full`).
    - If `role` (+ `location`/remote) is supplied → runs `search_jobs` for that role/location (or offers a matching saved session if one exists) and analyzes the results.
    - If neither is supplied → presents the lightweight `jobs://sessions` list and asks the user whether to analyze one of those saved sessions or a specific role + location/remote.
  - **Report Sections:** Market Overview & Sample Size, Top Technical & Domain Skills (must-have vs. nice-to-have), Seniority & Experience Expectations, Compensation Trends, Work Arrangement Split (remote/hybrid/onsite) & Notable Employers, Key Takeaways & Positioning Advice.
- [x] **Prompt 2 — Personalized Job Recommender (`personalized_job_recommender`):**
  - **Arguments:** `resume_filename` *(required)*, `session_id` *(optional; supports `"latest"`)*, `top_n` *(default `"5"`)*, `preferences` *(optional — remote-only, comp target, industries, etc.)*.
  - **When `session_id` is omitted:** Embed/show the lightweight `jobs://sessions` list and ask the user which saved session to recommend from (with `"latest"` supported).
  - **Report Sections:** Candidate Profile Snapshot, Top `N` Ranked Recommendations (Fit Rating, Why It Fits, Key Gaps/Trade-offs, Location/Salary check, Apply URL), Stretch Opportunities, Suggested Next `search_jobs` Queries.
- [x] **Prompt 3 — Create Match Report (`create_match_report`):**
  - **Arguments:** `resume_filename` *(required)*, `job_id` *(required)*.
  - **Report Sections:** Overall Match Score/Tier + Executive Verdict, Requirements Checklist Table (`Requirement` | `Met / Partial / Missing` | `Evidence from Resume`), Top Strengths to Highlight, Skill/Experience Gaps & Mitigation, Grounded Resume Tailoring Tips (no fabrication), Likely Interview Questions & Talking Points.
- [x] **Prompt Data Delivery Style:** **Direct Embedding with Fallback** — when `resume_filename`, `session_id`, or `job_id` is supplied, the server loads and embeds the relevant Markdown/DB content directly in the prompt message for 1-shot analysis in Claude Desktop; when optional arguments are omitted, falls back cleanly to listing options and asking the user.

---

## 7. Configuration, Project Structure & Operations

- [x] **Project Layout:** `src/job_search_server/` package layout (`config.py`, `logging_config.py`, `server.py`, `schemas.py`, `db/`, `services/providers/`, `tools/`, `resources/`, `prompts/`, plus `tests/`), along with root project docs: `README.md`, `ARCHITECTURE_DECISIONS.md`, `AGENT.md`, `CLAUDE.md`, and `PROGRESS.md` (detailed feature milestone tracker).
- [x] **Configuration & Secrets:** `pydantic-settings` reading `RAPIDAPI_KEY`, `RESUME_DIR` (default `data/resumes`), `JOB_DB_PATH` (default `data/sqlite_db/jobs.db`), `JSEARCH_HOST` (default `jsearch.p.rapidapi.com`), and `LOG_LEVEL` (default `INFO`) from `.env` (gitignored, with `.env.example` tracked) in local dev and from the `env` block in `claude_desktop_config.json` in Claude Desktop.
- [x] **Logging & Error Handling:** Python `logging` directed strictly to `sys.stderr` (protecting MCP `stdio` JSON-RPC) with clear, actionable error messages returned to Claude for user-recoverable issues (invalid filenames/IDs, expired `search_id`, RapidAPI `401`/`403`/`429`).
- [x] **Testing & Verification Plan:** Automated unit/integration tests with `pytest`, `pytest-asyncio`, and `respx` (mocked RapidAPI responses, SQLite DB upsert/dedup tests, generated sample PDF + path traversal tests, prompt rendering tests), followed by interactive testing in MCP Inspector (`uv run mcp dev`) and live smoke testing in Claude Desktop.

---

## Decision Log

| Date | Area | Decision | Notes / Rationale |
| :--- | :--- | :--- | :--- |
| 2026-11-30 | Stack | Python + `uv` | Fast dependency & virtual environment management; clean `uv run` launch from Claude Desktop. |
| 2026-11-30 | Target Client | Claude Desktop (`stdio`) | Local MCP server over `stdio`; must keep `stdout` strictly for JSON-RPC. |
| 2026-11-30 | Job Source | RapidAPI (initial) | Exact RapidAPI job API (e.g., JSearch) still to be selected. |
| 2026-11-30 | Search/Save Flow | Manual user selection | `search_jobs` returns results only; user decides which jobs to persist with `save_jobs`. |
| 2026-11-30 | DB Granularity | Search sessions | Organize saved jobs by search session (query, filters, timestamp). |
| 2026-11-30 | Resumes | Flat PDF folder → structured Markdown | All PDFs in one flat folder. Library choice open (`PyPDF2` is deprecated and lacks native PDF→Markdown conversion). |
| 2026-11-30 | Runtime | Python `>=3.11` | Modern typing, `asyncio` improvements, and strong compatibility across MCP/PDF libraries. |
| 2026-11-30 | MCP SDK | `mcp` Python SDK (`FastMCP`) | High-level decorator API (`@mcp.tool`, `@mcp.resource`, `@mcp.prompt`) with automatic schema generation from type hints. |
| 2026-11-30 | Job API | JSearch (RapidAPI) | Broad multi-board job aggregation via RapidAPI (`jsearch.p.rapidapi.com`). |
| 2026-11-30 | HTTP Client | `httpx.AsyncClient` + timeout/retry policy | Non-blocking async client; `5s` connect / `20s` read timeout, max 2 retries with exponential backoff on network/`5xx`, clear messages on `401`/`403`/`429`. |
| 2026-11-30 | Search/Save Handoff | Ephemeral in-memory search cache (`search_id` + `job_ids`) | Keeps Claude's context lean with concise summaries while letting `save_jobs` persist full descriptions without Claude re-emitting large payloads. |
| 2026-11-30 | Provider Abstraction | `JobSearchProvider` `Protocol` + `JSearchProvider` | Low-overhead abstraction so additional/replacement job APIs can be added without changing MCP tools or DB code. |
| 2026-12-01 | DB Engine & ORM | SQLite + SQLAlchemy 2.0 (async with `aiosqlite`) | Local single-file SQLite DB with typed SQLAlchemy ORM models and non-blocking async sessions compatible with `FastMCP`. |
| 2026-12-01 | DB Schema | 3-table many-to-many (`search_sessions`, `jobs`, `session_jobs`) | Stores each unique job once while letting multiple search sessions reference it cleanly via an association table. |
| 2026-12-01 | DB Deduplication | Upsert on `(source, external_id)` + link in `session_jobs` | Prevents duplicate job rows across sessions while keeping job metadata fresh on re-save. |
| 2026-12-01 | DB Path & Init | `JOB_DB_PATH` env var + `create_all` on startup (`WAL` + `foreign_keys=ON`) | Zero-friction local setup for Claude Desktop without migration overhead for v1. |
| 2026-12-01 | PDF-to-Markdown | `pymupdf4llm` | Fast, lightweight, layout-aware PDF → structured Markdown without heavy ML dependencies; easy to extend with `mammoth` + `markdownify` for `.docx` later. |
| 2026-12-01 | Resume Caching & Security | In-memory `(filename, mtime)` cache + strict `RESUME_DIR` `.pdf`-only validation | Instant repeated reads with automatic invalidation on file edits; prevents path traversal outside the resume folder. |
| 2026-12-01 | MCP Resources | `resumes://` and `jobs://` URI schemes with tiered detail | Keeps list/session context lean with summaries while exposing full descriptions on demand (`jobs://saved/{job_id}`, `jobs://sessions/{session_id}/full`). |
| 2026-12-01 | Prompt 1 (`job_market_analysis`) | Explicit scope check (saved session vs. role + location/remote) | Prevents blindly loading all sessions; lets user analyze either a specific saved session or a fresh role/location/remote market snapshot. |
| 2026-12-01 | Prompt 2 (`personalized_job_recommender`) | Ranked profile-to-session recommender; session picker when `session_id` omitted | Keeps recommendations focused on an intentional session (with `"latest"` shortcut) and outputs actionable fit/gap rationale + next search ideas. |
| 2026-12-01 | Prompt 3 (`create_match_report`) | Grounded resume-to-job match report (`resume_filename` + `job_id`) | Structured checklist table, strengths, gaps, non-fabricated tailoring tips, and interview prep. |
| 2026-12-01 | Prompt Data Delivery | Direct embedding with graceful fallback | Faster 1-shot execution in Claude Desktop when IDs/filenames are provided; interactive clarification when omitted. |
| 2026-12-01 | Project Layout & Docs | `src/job_search_server/` layout + `AGENT.md`, `CLAUDE.md`, `PROGRESS.md` | Clear separation of MCP handlers, services, and DB repository, plus dedicated agent guidelines and granular milestone tracking. |
| 2026-12-01 | Config, Logging & Testing | `pydantic-settings`, `stderr`-only logging, `pytest` + `respx` + MCP Inspector | Safe `stdio` operation, clean env-based secrets for Claude Desktop, and repeatable automated + interactive verification. |
| 2026-12-15 | MCP SDK 2.x | `MCPServer` + callable lifespan providers for static resources | `mcp>=2.3.0` replaced `FastMCP` with `MCPServer` and disallows `Context` parameters on static resources; passing zero-arg callable providers keeps lifespan wiring clean for both static resources and templates. |
| 2026-12-15 | Default Data Paths | `RESUME_DIR=data/resumes`, `JOB_DB_PATH=data/sqlite_db/jobs.db` | Separates local PDFs and SQLite files (`.db`, `-wal`, `-shm`) cleanly under gitignored `data/` subdirectories. |
| 2026-12-15 | JSearch Endpoint | Migrate `/search` → `/search-v2` (`data.jobs` envelope) | RapidAPI retired `/search` (HTTP 404); `/search-v2` returns `data: {"jobs": [...], "cursor": ...}` while keeping legacy list fallback in `_parse_response`. |
| 2026-12-16 | Job Deduplication | Prefer `job_uid` over volatile `job_id` + fallback to `(source, apply_url)` | JSearch `/search-v2` `job_id` embeds a rotating Google Jobs token while `job_uid` stays stable; falling back to `(source, apply_url)` on non-matching `external_id` also upgrades legacy rows cleanly. |
| 2026-12-16 | Read-Only Tools | Mirror `resumes://` and `jobs://` with read-only MCP tools | Claude Desktop restricts MCP resources to user `+` attachments and does not let the model fetch resource templates mid-chat; thin read-only tools (`list_resumes`, `read_resume`, `list_sessions`, `get_session`, `list_saved_jobs`, `get_saved_job`) enable seamless conversational workflows while keeping all 7 resources intact. |
