# Implementation Progress & Milestones — Job Search MCP Server

Tracks granular feature implementation milestones aligned with [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md). Check off each item only after it is implemented and verified.

---

## Milestone 0: Architecture & Planning Docs
- [x] Finalize architectural decisions across all 7 sections in `ARCHITECTURE_DECISIONS.md`
- [x] Create `AGENT.md` with engineering invariants, repo layout, and workflow rules
- [x] Create `CLAUDE.md` with concise project context and commands
- [x] Create `PROGRESS.md` with detailed implementation milestones

---

## Milestone 1: Project Bootstrap, Configuration & Logging
- [x] Initialize `uv` project and configure `pyproject.toml` (`requires-python = ">=3.11"`, `src/` layout)
- [x] Add runtime dependencies: `mcp[cli]`, `httpx`, `sqlalchemy[asyncio]`, `aiosqlite`, `pymupdf4llm`, `pydantic`, `pydantic-settings`
- [x] Add dev dependencies: `pytest`, `pytest-asyncio`, `respx`, `ruff`
- [x] Configure console script entrypoint `job-search-server` in `pyproject.toml`
- [x] Create `.gitignore` (ignoring `.env`, `.venv/`, `__pycache__/`, `data/`, `*.db`, `*.db-wal`, `*.db-shm`, `.pytest_cache/`)
- [x] Create `.env.example` documenting `RAPIDAPI_KEY`, `RESUME_DIR`, `JOB_DB_PATH`, `JSEARCH_HOST`, `LOG_LEVEL`
- [x] Create `src/job_search_server/` package directory skeleton (`db/`, `services/providers/`, `tools/`, `resources/`, `prompts/`, `tests/`)
- [x] Implement `src/job_search_server/config.py` using `pydantic-settings` with path normalization and validation
- [x] Implement `src/job_search_server/logging_config.py` routing all logs strictly to `sys.stderr`
- [x] Write unit tests in `tests/test_config.py` verifying env var loading, defaults, and missing-required-var validation

---

## Milestone 2: Canonical Schemas & Database Layer (SQLite + Async SQLAlchemy)
- [x] Implement `src/job_search_server/schemas.py` with Pydantic models:
  - [x] `SearchFilters` (`query`, `location`, `country`, `date_posted`, `remote_only`, `employment_types`, `page`, `num_pages`)
  - [x] `JobRecord` (canonical normalized job fields)
  - [x] `JobSummary` (concise context-friendly projection with ~300-char snippet)
  - [x] `SearchSessionSummary` & `SearchSessionDetail`
  - [x] `SaveJobsResult` (session ID, saved count, newly created vs. updated job counts)
- [x] Implement `src/job_search_server/db/models.py` with SQLAlchemy 2.0 async declarative models:
  - [x] `session_jobs` association table (`session_id`, `job_id`, `saved_at`, composite PK `(session_id, job_id)`)
  - [x] `SearchSession` ORM model (`id`, `query`, `location`, `filters_json`, `source`, `notes`, `created_at`, `jobs` relationship)
  - [x] `Job` ORM model (`id`, `source`, `external_id`, `title`, `company`, `location`, `is_remote`, `employment_type`, `salary_min`, `salary_max`, `salary_currency`, `salary_period`, `description`, `apply_url`, `publisher`, `posted_at`, `created_at`, `updated_at`, unique constraint on `(source, external_id)`)
- [x] Implement `src/job_search_server/db/engine.py`:
  - [x] Auto-create parent directory for `JOB_DB_PATH`
  - [x] Create async SQLAlchemy engine (`sqlite+aiosqlite:///...`) and `async_sessionmaker`
  - [x] Attach connect listener setting `PRAGMA foreign_keys = ON` and `PRAGMA journal_mode = WAL`
  - [x] Implement `init_db()` running `Base.metadata.create_all`
- [x] Implement `src/job_search_server/db/repository.py`:
  - [x] `save_search_session(filters, source, jobs, notes=None)` with upsert on `(source, external_id)` (fallback on `apply_url` if `external_id` absent) and linking in `session_jobs`
  - [x] `list_sessions()` returning sessions newest-first with job counts
  - [x] `get_latest_session_id()` supporting `"latest"` shortcut in prompts
  - [x] `get_session(session_id, include_full_descriptions=False)`
  - [x] `list_saved_jobs(limit=...)` returning unique saved jobs newest-first
  - [x] `get_job(job_id)` returning full job record + associated session IDs
- [x] Write unit/integration tests in `tests/test_db.py`:
  - [x] Verify DB auto-initialization, `WAL` mode, and `foreign_keys = ON`
  - [x] Verify creating a session and linking multiple jobs
  - [x] Verify deduplication & upsert when saving an existing job in a second search session (1 row in `jobs`, 2 rows in `session_jobs`, updated mutable fields)
  - [x] Verify `list_sessions`, `get_latest_session_id`, `get_session`, `list_saved_jobs`, and `get_job` (including missing ID handling)

---

## Milestone 3: Job Search Service (JSearch Provider + Ephemeral Cache)
- [x] Implement `src/job_search_server/services/providers/base.py` defining `JobSearchProvider` `Protocol` and provider exception types (`ProviderAuthError`, `ProviderRateLimitError`, `ProviderUnavailableError`)
- [x] Implement `src/job_search_server/services/providers/jsearch.py` (`JSearchProvider`):
  - [x] Build JSearch `/search` query string (`query` + optional `location`) and query params (`country`, `date_posted`, `work_from_home`, `employment_types`, `page`, `num_pages`)
  - [x] Configure `httpx.AsyncClient` with `5s` connect / `20s` read timeout and RapidAPI headers (`x-rapidapi-key`, `x-rapidapi-host`)
  - [x] Implement retry logic: max 2 retries with exponential backoff (`1s`, `2s`) on network errors, timeouts, and `5xx` responses; no retry on `4xx`
  - [x] Map `401`/`403` → `ProviderAuthError` and `429` → `ProviderRateLimitError` with clear user-facing messages
  - [x] Normalize raw JSearch JSON items into canonical `JobRecord` objects (handling missing/optional salary, location, remote flag, posted timestamp, publisher, and apply URL)
- [x] Implement `src/job_search_server/services/search_cache.py`:
  - [x] Ephemeral in-memory store keyed by generated `search_id` holding `(filters, source, jobs_by_id, created_at)`
  - [x] Configurable TTL and max cached session cap (evicting oldest entries)
  - [x] Lookup helper returning matched jobs + reporting any unknown `job_ids` cleanly
- [x] Write unit tests in `tests/test_jsearch.py` and `tests/test_search_cache.py` using `respx`:
  - [x] Verify request headers, query params, and JSearch response normalization
  - [x] Verify retry on `500`/`503`/timeout succeeds on subsequent attempt
  - [x] Verify no retry on `401`/`403`/`429` and clean error messages
  - [x] Verify `search_cache` storage, retrieval, partial/missing `job_ids`, eviction, and TTL expiry

---

## Milestone 4: Resume Service (`pymupdf4llm` + Cache + Path Security)
- [x] Implement `src/job_search_server/services/resumes.py`:
  - [x] `list_resumes()` scanning `RESUME_DIR` (non-recursive, flat folder) for `.pdf` files (case-insensitive) returning `filename`, `last_modified`, `size_bytes`, and `resumes://{filename}` URI
  - [x] Strict path validation helper: reject `..`, `/` or `\` separators, non-`.pdf` extensions, missing files, and symlinks resolving outside `RESUME_DIR`
  - [x] PDF → structured Markdown conversion using `pymupdf4llm.to_markdown(...)` offloaded via `asyncio.to_thread`
  - [x] In-memory cache keyed by `(filename, mtime)` with automatic invalidation when a PDF is modified on disk
  - [x] Clear errors when `RESUME_DIR` does not exist or requested filename is not found
- [x] Write unit tests in `tests/test_resumes.py` (generating temporary sample PDFs via `pymupdf` in tests):
  - [x] Verify listing flat PDFs ignores subdirectories and non-PDF files
  - [x] Verify structured Markdown extraction from sample resume PDF
  - [x] Verify cache hit on repeated read and cache invalidation when file `mtime`/content changes
  - [x] Verify path traversal attempts (`../secret.pdf`, `sub/file.pdf`, absolute paths, `.txt` files) are rejected

---

## Milestone 5: MCP Tools (`search_jobs` & `save_jobs`)
- [x] Implement `src/job_search_server/tools/search.py`:
  - [x] Register `search_jobs` tool with typed parameters (`query`, `location`, `country="us"`, `date_posted="all"`, `remote_only=False`, `employment_types=None`, `page=1`, `num_pages=1`)
  - [x] Enforce `num_pages` cap (`1–3`) and clear validation errors
  - [x] Invoke `JSearchProvider`, cache full results under a new `search_id`, and return `search_id`, query metadata, total count, and concise `JobSummary` list
  - [x] Catch provider errors and return actionable, user-readable error messages
- [x] Implement `src/job_search_server/tools/save.py`:
  - [x] Register `save_jobs(search_id: str, job_ids: list[str], notes: str | None = None)` tool
  - [x] Validate `search_id` exists in cache and `job_ids` is non-empty (returning clear guidance if cache expired or IDs don't match)
  - [x] Persist selected full `JobRecord`s and search metadata via `repository.save_search_session(...)`
  - [x] Return created `session_id`, saved job count, newly inserted vs. updated counts, and list of persisted DB `job_id`s
- [x] Write integration tests in `tests/test_tools.py`:
  - [x] End-to-end mocked `search_jobs` → selective `save_jobs` → verify SQLite rows contain full unclipped descriptions
  - [x] Verify saving overlapping jobs across two searches deduplicates cleanly
  - [x] Verify error paths: invalid `num_pages`, expired `search_id`, unknown `job_ids`, RapidAPI `429`

---

## Milestone 6: MCP Resources (`resumes://` & `jobs://`)
- [x] Implement `src/job_search_server/resources/resumes.py`:
  - [x] Static resource `resumes://list` (`application/json`) listing available PDFs and URIs
  - [x] Resource template `resumes://{filename}` (`text/markdown`) returning structured Markdown resume content
- [x] Implement `src/job_search_server/resources/jobs.py`:
  - [x] Static resource `jobs://sessions` (`application/json`) listing all saved sessions + job counts
  - [x] Resource template `jobs://sessions/{session_id}` (`application/json`) returning session metadata + concise `JobSummary` list
  - [x] Resource template `jobs://sessions/{session_id}/full` (`application/json`) returning session metadata + full job descriptions
  - [x] Static resource `jobs://saved` (`application/json`) listing unique saved jobs (concise summaries, newest first)
  - [x] Resource template `jobs://saved/{job_id}` (`application/json`) returning full job record + associated session IDs
- [x] Write unit/integration tests in `tests/test_resources.py`:
  - [x] Verify all 7 resource URIs/templates return valid JSON/Markdown payloads
  - [x] Verify tiered detail behavior (summaries truncated vs. full descriptions on detail URIs)
  - [x] Verify clean error handling for nonexistent filenames, `session_id`, and `job_id`

---

## Milestone 7: MCP Prompts (`job_market_analysis`, `personalized_job_recommender`, `create_match_report`)
- [x] Implement `src/job_search_server/prompts/market_analysis.py` (`job_market_analysis`):
  - [x] Support optional `session_id` (including `"latest"`), `role`, `location`, `remote_only`
  - [x] Scope-resolution logic:
    - [x] `session_id` supplied → embed `jobs://sessions/{id}/full` data directly
    - [x] `role` (+ `location`/remote) supplied → instruct Claude to run `search_jobs` (or confirm matching saved session) and analyze results
    - [x] Neither supplied → embed lightweight `jobs://sessions` list and instruct Claude to ask whether to analyze a saved session or a specific role + location/remote
  - [x] Enforce 6 structured report sections (Market Overview & Sample Size, Top Skills, Seniority, Compensation Trends, Work Arrangement & Employers, Takeaways)
- [x] Implement `src/job_search_server/prompts/recommender.py` (`personalized_job_recommender`):
  - [x] Accept `resume_filename` (required), `session_id` (optional, supports `"latest"`), `top_n` (default `"5"`), `preferences` (optional)
  - [x] Direct-embed resume Markdown; if `session_id` is supplied, direct-embed that session's jobs; if omitted, embed lightweight `jobs://sessions` list and instruct Claude to ask which saved session to use
  - [x] Enforce 4 structured sections (Profile Snapshot, Top `N` Ranked Recommendations, Stretch Opportunities, Suggested Next `search_jobs` Queries)
- [x] Implement `src/job_search_server/prompts/match_report.py` (`create_match_report`):
  - [x] Accept `resume_filename` (required) and `job_id` (required)
  - [x] Direct-embed both resume Markdown and full saved job record (with graceful error guidance if either is not found)
  - [x] Enforce 6 structured sections (Overall Match Score/Verdict, Requirements Checklist Table, Top Strengths, Gaps & Mitigation, Grounded Resume Tailoring Tips with strict no-fabrication rule, Interview Questions & Talking Points)
- [x] Write unit tests in `tests/test_prompts.py`:
  - [x] Verify all 3 prompt branches (direct embedding, `"latest"`, omitted `session_id` fallback, `role`+`location` market analysis, missing resume/job/session error handling)

---

## Milestone 8: Server Wiring, MCP Inspector & Claude Desktop Integration
- [x] Implement `src/job_search_server/server.py`:
  - [x] Configure `FastMCP("job-search-server", lifespan=...)`
  - [x] Lifespan initializes `stderr` logging, SQLite DB (`init_db()`), shared `httpx.AsyncClient`, `SearchCache`, and `ResumeService`, and cleanly closes DB engine + HTTP client on shutdown
  - [x] Register all tools, resources, and prompts
  - [x] Expose `main()` calling `mcp.run(transport="stdio")`
- [x] Verify zero `stdout` output during startup and tool/resource execution
- [x] Run full `uv run pytest` test suite and confirm 100% pass rate
- [x] Verify interactively in **MCP Inspector** (`uv run mcp dev src/job_search_server/server.py`):
  - [x] `search_jobs` returns concise results + `search_id`
  - [x] `save_jobs` persists selected jobs to local SQLite
  - [x] `resumes://list` and `resumes://{filename}` render clean structured Markdown
  - [x] `jobs://sessions`, `jobs://sessions/{id}`, `jobs://sessions/{id}/full`, `jobs://saved`, `jobs://saved/{id}` return expected data
  - [x] All 3 prompts render cleanly with both supplied and omitted optional arguments
- [x] Document exact `claude_desktop_config.json` snippet (`uv --directory ... run job-search-server` + `env` block)
- [x] Complete end-to-end smoke test inside **Claude Desktop** with live RapidAPI JSearch key and real local resume PDFs
