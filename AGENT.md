# Agent Guidelines — Job Search MCP Server

This document defines the working rules, architectural invariants, and conventions for any AI coding agent contributing to `job_search_server`.

Before making changes, always review:
- [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md) — authoritative record of all locked-in technical decisions.
- [PROGRESS.md](PROGRESS.md) — granular milestone checklist; update and check off tasks as each feature is implemented and verified.

---

## 1. Project Overview

A local **Model Context Protocol (MCP)** server built in **Python (`>=3.11`)** with **`uv`** and **`MCPServer`** (`mcp>=2.3.0`, successor to `FastMCP`) for **Claude Desktop** (`stdio` transport). It provides:
- **Tools:** `search_jobs` (JSearch via RapidAPI), `save_jobs` (user-selected persistence into local SQLite search sessions), and read-only mirror tools (`list_resumes`, `read_resume`, `list_sessions`, `get_session`, `list_saved_jobs`, `get_saved_job`) for direct chat access in Claude Desktop.
- **Resources:** `resumes://` (flat local folder of PDFs converted to structured Markdown) and `jobs://` (saved search sessions and jobs in SQLite).
- **Prompts:** `job_market_analysis`, `personalized_job_recommender`, and `create_match_report`.

---

## 2. Non-Negotiable Architectural Invariants

1. **Protect `stdout` (`stdio` transport):**
   - Never call `print()` or configure logging to `sys.stdout`. `stdout` is exclusively reserved for MCP JSON-RPC messages.
   - All logs (and PyMuPDF diagnostics via `pymupdf.set_messages(stream=sys.stderr)`) must go to `sys.stderr`.
2. **Async-first runtime:**
   - Use `httpx.AsyncClient` (never `http.client` or synchronous `requests`).
   - Use async SQLAlchemy 2.0 (`sqlite+aiosqlite`).
   - Offload CPU/file-bound PDF discovery and parsing (`pymupdf4llm`) via `asyncio.to_thread` so the event loop stays responsive.
3. **Search-then-Save separation & ephemeral cache:**
   - `search_jobs` must **never** auto-persist results to SQLite. It caches full normalized results in memory under a temporary `search_id` and returns concise summaries to Claude.
   - `save_jobs(search_id, job_ids, ...)` reads full job records and search metadata from the cache and writes a `SearchSession` + upserted `Job` rows + `session_jobs` links.
4. **Database rules:**
   - 3-table many-to-many schema: `search_sessions`, `jobs`, and `session_jobs`.
   - Enable `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, and `PRAGMA busy_timeout = 5000` on SQLite connections.
   - Deduplicate `jobs` on `(source, external_id)` (fallback to `apply_url` if `external_id` is missing) using upsert semantics.
5. **External HTTP resilience:**
   - `httpx.AsyncClient` with `5s` connect / `20s` read timeout targeting JSearch `/search-v2` (supporting both v2 `data.jobs` and legacy list `data` payloads).
   - Max 2 retries with exponential backoff (`1s`, `2s`) on transient network/timeout/`5xx` errors only.
   - Never retry `4xx`; surface clear, actionable error messages (including upstream JSON details when present) for `401`, `403`, `429`, and other `4xx` responses.
   - Keep JSearch behind the `JobSearchProvider` `Protocol`.
6. **Resume parsing & path security:**
   - Parse PDFs with `pymupdf4llm` and cache Markdown in memory keyed by `(filename, mtime_ns)`.
   - Strictly resolve filenames inside `RESUME_DIR`, reject path traversal (`..`, separators, symlinks escaping `RESUME_DIR`), and permit `.pdf` files only (case-insensitive).
7. **MCP SDK 2.x conventions:**
   - Static resources (`resumes://list`, `jobs://sessions`, `jobs://saved`) cannot accept a `Context` parameter in `mcp>=2.3.0`; pass lifespan-backed dependencies via zero-argument callable providers.
   - Keep `server.py` free of `from __future__ import annotations` when defining `@dataclass` types so `uv run mcp dev src/job_search_server/server.py` loads cleanly under Python 3.11.
8. **Secrets & local data hygiene:**
   - Read all configuration via `pydantic-settings` (`RAPIDAPI_KEY`, `RESUME_DIR`, `JOB_DB_PATH`, `JSEARCH_HOST`, `LOG_LEVEL`).
   - Never commit `.env`, API keys, personal resume PDFs (`data/resumes/*`), or SQLite files (`data/sqlite_db/*`, `*.db*`).
   - Never include machine-specific local paths or OS usernames in `*.md`, `.env.example`, or config/source files—always use generic placeholders (e.g., `/path/to/job_search_server`).

---

## 3. Repository Layout & Layer Boundaries

```text
job_search_server/
├── README.md
├── ARCHITECTURE_DECISIONS.md
├── AGENT.md
├── CLAUDE.md
├── PROGRESS.md
├── pyproject.toml
├── .env.example
├── src/job_search_server/
│   ├── config.py                  # pydantic-settings configuration
│   ├── logging_config.py          # stderr-only logging setup
│   ├── schemas.py                 # Pydantic DTOs shared across layers
│   ├── server.py                  # MCPServer instance, lifespan, registration, main()
│   ├── db/
│   │   ├── engine.py              # Async SQLAlchemy engine, PRAGMAs, init_db
│   │   ├── models.py              # SearchSession, Job, session_jobs
│   │   └── repository.py          # Session/job persistence & query methods
│   ├── services/
│   │   ├── providers/
│   │   │   ├── base.py            # JobSearchProvider Protocol & exceptions
│   │   │   └── jsearch.py         # JSearch RapidAPI (/search-v2) provider
│   │   ├── search_cache.py        # Ephemeral in-memory search_id cache
│   │   └── resumes.py             # pymupdf4llm parsing, mtime cache, path guard
│   ├── tools/
│   │   ├── search.py              # search_jobs MCP tool
│   │   ├── save.py                # save_jobs MCP tool
│   │   ├── resumes.py             # read-only list_resumes & read_resume tools
│   │   └── jobs.py                # read-only list_sessions, get_session, list_saved_jobs, get_saved_job tools
│   ├── resources/
│   │   ├── resumes.py             # resumes://list & resumes://{filename}
│   │   └── jobs.py                # jobs://sessions* & jobs://saved*
│   └── prompts/
│       ├── _helpers.py            # Shared prompt dependency & parsing helpers
│       ├── market_analysis.py     # job_market_analysis prompt
│       ├── recommender.py         # personalized_job_recommender prompt
│       └── match_report.py        # create_match_report prompt
└── tests/                         # pytest + pytest-asyncio + respx test suite
```

**Boundary rule:** Keep `tools/`, `resources/`, and `prompts/` thin—delegate API calls, PDF parsing, caching, and database queries to `services/` and `db/repository.py`.

---

## 4. Development & Verification Workflow

1. **Follow `PROGRESS.md` sequentially** unless the user directs otherwise.
2. **Use `uv` for all dependency and execution commands:**
   - `uv sync` — install/sync dependencies
   - `uv add <pkg>` / `uv add --dev <pkg>` — manage dependencies
   - `uv run pytest` — run automated test suite
   - `uv run ruff check src tests` — run linter
   - `uv run mcp dev src/job_search_server/server.py` — launch MCP Inspector
   - `uv run job-search-server` — run the server entrypoint
3. **Test every milestone before checking it off:**
   - Mock external RapidAPI calls with `respx` (do not hit live RapidAPI in unit tests).
   - Use temporary/in-memory SQLite databases and generated sample PDFs in tests.
4. **Update tracking docs:**
   - Check off completed subtasks in `PROGRESS.md` right after tests pass.
   - If an architectural change is requested mid-build, update `ARCHITECTURE_DECISIONS.md` and its Decision Log first.
