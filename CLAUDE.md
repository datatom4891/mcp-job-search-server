# CLAUDE.md — Job Search MCP Server

Project guidance for Claude when working on this repository. See [AGENT.md](AGENT.md) for full engineering rules, [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md) for locked-in design decisions, and [PROGRESS.md](PROGRESS.md) for the milestone checklist.

---

## Quick Reference

- **Stack:** Python `>=3.11`, `uv`, official `mcp` Python SDK (`FastMCP`), `httpx`, SQLite + async SQLAlchemy 2.0 (`aiosqlite`), `pymupdf4llm`, `pydantic-settings`.
- **Target Client & Transport:** Claude Desktop over `stdio`.
- **Job Search Provider:** JSearch via RapidAPI (`jsearch.p.rapidapi.com`), wrapped behind `JobSearchProvider` (`Protocol`).

## Essential Commands

```powershell
# Install / sync environment
uv sync

# Run tests
uv run pytest

# Inspect MCP tools, resources, and prompts interactively
uv run mcp dev src/job_search_server/server.py

# Run MCP server directly (stdio)
uv run job-search-server
```

## Critical Constraints

- **Never write to `stdout`** (`print()` breaks `stdio` JSON-RPC). Always log to `sys.stderr`.
- **Never auto-save in `search_jobs`:** Cache full normalized results in memory by `search_id`, return concise summaries, and persist only user-chosen `job_ids` in `save_jobs`.
- **SQLite 3-table schema:** `search_sessions`, `jobs`, and `session_jobs` (many-to-many). Always enforce `PRAGMA foreign_keys = ON` and `WAL` mode, and upsert `jobs` on `(source, external_id)`.
- **Tiered resource payloads:** Keep `jobs://sessions`, `jobs://sessions/{session_id}`, and `jobs://saved` concise; reserve full descriptions for `jobs://saved/{job_id}` and `jobs://sessions/{session_id}/full`.
- **Prompt behavior:**
  - Direct-embed resume/session/job data when IDs/filenames are supplied; fall back gracefully when omitted.
  - `job_market_analysis` must first determine whether the user wants a **saved session** or a **role + location/remote** analysis before loading full job descriptions.
  - `personalized_job_recommender` must present `jobs://sessions` and ask the user to pick a session when `session_id` is omitted (supporting `"latest"`).
  - `create_match_report` must ground all resume tailoring tips in real resume evidence—never fabricate experience.
- **Resume path safety:** Only allow `.pdf` files directly inside `RESUME_DIR`; reject `..`, path separators, and escaping symlinks.
- **Keep `PROGRESS.md` current:** Check off each subtask in [PROGRESS.md](PROGRESS.md) once implemented and verified with tests.
