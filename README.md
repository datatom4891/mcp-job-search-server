# Job Search MCP Server

A local Model Context Protocol (MCP) server built with **Python (`>=3.11`)**, **`uv`**, and the official **`mcp` Python SDK (`MCPServer`)** for **Claude Desktop** (`stdio` transport). It combines live job searching via RapidAPI **JSearch (`/search-v2`)**, user-selected SQLite search session persistence, local PDF resume parsing to structured Markdown (`pymupdf4llm`), and grounded career analysis prompts.

---

## Prerequisites

1. **Python `>=3.11`** and **[`uv`](https://docs.astral.sh/uv/)** installed.
2. **Claude Desktop** installed.
3. **RapidAPI JSearch API Key:**
   - Sign in at [RapidAPI](https://rapidapi.com/), search for **JSearch** (by OpenWeb Ninja), and subscribe to a plan (the **Basic / Free** tier works).
   - Copy your **`X-RapidAPI-Key`** from the JSearch Endpoints tab.
4. **Local PDF Resumes (optional but recommended):** One or more `.pdf` resumes to place in your resume folder.

---

## Local Setup

1. **Install dependencies:**
   ```powershell
   uv sync
   ```
2. **Configure environment variables:**
   Copy `.env.example` to `.env` and fill in your RapidAPI key and paths:
   ```env
   RAPIDAPI_KEY=your_rapidapi_key_here
   JSEARCH_HOST=jsearch.p.rapidapi.com
   RESUME_DIR=data/resumes
   JOB_DB_PATH=data/sqlite_db/jobs.db
   LOG_LEVEL=INFO
   ```
3. **Add your resumes:**
   Place your `.pdf` resume files directly inside `data/resumes/` (or your custom `RESUME_DIR`).
   - `RESUME_DIR` is scanned **non-recursively** (flat folder; subfolders and non-`.pdf` files are ignored).
   - Parsed Markdown is cached in memory by `(filename, mtime_ns)`, so editing or replacing a PDF on disk refreshes automatically without restarting Claude Desktop.
   - `.env`, `data/resumes/*`, and `data/sqlite_db/*` are gitignored.

---

## Connect to Claude Desktop

Add `job-search-server` to your `claude_desktop_config.json`:
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "job-search-server": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/job_search_server",
        "run",
        "job-search-server"
      ],
      "env": {
        "RAPIDAPI_KEY": "your_rapidapi_key_here",
        "JSEARCH_HOST": "jsearch.p.rapidapi.com",
        "RESUME_DIR": "/path/to/job_search_server/data/resumes",
        "JOB_DB_PATH": "/path/to/job_search_server/data/sqlite_db/jobs.db",
        "LOG_LEVEL": "INFO"
      }
    }
  }
}
```

### Important Setup Notes
- **Replace the placeholders:** Set `/path/to/job_search_server` to the cloned repo path on your machine and replace `your_rapidapi_key_here` with your real RapidAPI key.
- **Windows path formatting:** In JSON, escape backslashes (e.g., `C:\\path\\to\\job_search_server`) or use forward slashes (`C:/path/to/job_search_server`).
- **Environment precedence:** Values in the `"env"` block override `.env`. If you already configured `.env` and prefer not to duplicate secrets in `claude_desktop_config.json`, you can omit `"RAPIDAPI_KEY"` from `"env"` and the server will read it from `.env`.
- **Full restart required:** After saving `claude_desktop_config.json`, **fully quit Claude Desktop** (on Windows, exit from the system tray icon—not just closing the window) and reopen it.
- **Verify connection:** Open a new chat, open the **Connectors / MCP** menu, and confirm `job-search-server` is **Connected** with **8 tools** and **3 prompts** available.

---

## How to Use in Claude Desktop

### 1. Search → Review → Save Workflow
`search_jobs` intentionally **never auto-saves** results to SQLite—it caches full descriptions in memory under a temporary `search_id` and returns concise summaries so you only store jobs you actually care about.

Try prompts like:
- *"Search for remote Python Engineer jobs posted this week in the US (1 page), don't save anything yet."*
- *"Save the top 2 roles from that search with notes 'Remote Python shortlist'."*

Saving an overlapping job across multiple searches deduplicates automatically (preferring JSearch's stable `job_uid` with fallback to `apply_url`) and links the job to every session it appeared in.

### 2. Browse Resumes & Saved Jobs in Chat
Claude Desktop treats MCP resources as user-attached (`+` menu), so this server also provides **read-only tools** that Claude can invoke directly mid-conversation:
- *"List my available resumes and summarize `my_resume.pdf`."* → calls `list_resumes` and `read_resume`.
- *"Show my saved search sessions and full descriptions for the latest session."* → calls `list_sessions` and `get_session(session_id="latest", include_full_descriptions=true)`.
- *"Show full details for saved job #1."* → calls `get_saved_job(job_id=1)`.

*(You can also attach static resources—`resumes://list`, `jobs://sessions`, `jobs://saved`—directly from the `+` → **Add from `job-search-server`** menu.)*

### 3. Run the 3 Built-in Career Prompts
Click the **`+`** menu in Claude Desktop's chat box → **Add from `job-search-server`** and select one of the built-in prompts. When you supply a `resume_filename`, `session_id`, or `job_id`, the server **direct-embeds** the resume Markdown and full SQLite job details right into the prompt for 1-shot analysis:

| Prompt | Key Arguments | Example Inputs | Output |
| :--- | :--- | :--- | :--- |
| **`job_market_analysis`** | `session_id` *(optional; supports `"latest"`)*, `role`, `location` *(supports `"remote"`)*, `remote_only` | `session_id: "latest"` **or** `role: "Data Engineer"`, `location: "remote"` **or** leave all blank to pick a scope | 6-section market report (sample size, must-have vs. nice-to-have skills, seniority, compensation trends, remote/hybrid/onsite & employers, positioning advice) |
| **`personalized_job_recommender`** | `resume_filename` *(required)*, `session_id` *(optional; supports `"latest"`)*, `top_n` *(default `"5"`)*, `preferences` *(optional)* | `resume_filename: "my_resume.pdf"`, `session_id: "latest"`, `top_n: "3"`, `preferences: "Remote only"` | 4-section report (profile snapshot, top `N` ranked recommendations, stretch roles, suggested next `search_jobs` queries) |
| **`create_match_report`** | `resume_filename` *(required)*, `job_id` *(required, numeric DB ID)* | `resume_filename: "my_resume.pdf"`, `job_id: "1"` | 6-section match report (score & verdict, requirements checklist table, strengths, gaps & mitigation, strict no-fabrication resume tailoring tips, interview questions & talking points) |

---

## Capabilities Reference

- **Tools (8)**
  - `search_jobs` — Queries RapidAPI JSearch (`/search-v2`) with filters (`query`, `location`, `country`, `date_posted`, `remote_only`, `employment_types`, `page`, `num_pages` 1–3); returns concise summaries + temporary `search_id`.
  - `save_jobs` — Persists user-selected `external_id`s from a cached `search_id` into a new SQLite `SearchSession` with optional `notes`.
  - `list_resumes`, `read_resume` *(read-only)* — Discover local `.pdf` resumes and read cached structured Markdown.
  - `list_sessions`, `get_session`, `list_saved_jobs`, `get_saved_job` *(read-only)* — Query saved sessions (tiered summaries vs. full descriptions, supports `"latest"`) and unique saved jobs with linked `session_ids`.
- **Resources & Templates (7)** *(Inspector display titles in parentheses)*
  - `resumes://list` *(Available PDF Resumes, `application/json`)*
  - `resumes://{filename}` *(Resume Markdown Content, `text/markdown`)*
  - `jobs://sessions` *(Saved Job Search Sessions, `application/json`)*
  - `jobs://sessions/{session_id}` *(Saved Search Session (Summaries), `application/json`)*
  - `jobs://sessions/{session_id}/full` *(Saved Search Session (Full Descriptions), `application/json`)*
  - `jobs://saved` *(All Saved Jobs (Summaries), `application/json`)*
  - `jobs://saved/{job_id}` *(Saved Job Detail, `application/json`)*
- **Prompts (3)**
  - `job_market_analysis`, `personalized_job_recommender`, `create_match_report`

---

## Development & Testing

```powershell
# Run automated test suite (mocked RapidAPI via respx, temp SQLite & generated PDFs)
uv run pytest

# Run linter
uv run ruff check .

# Launch interactive MCP Inspector
uv run mcp dev src/job_search_server/server.py
```

To test `save_jobs` in MCP Inspector, run `search_jobs` first, then paste its `search_id` and a JSON array of `external_id` strings into `job_ids` (no trailing comma):
```json
["<external_id_1>", "<external_id_2>"]
```

---

## Troubleshooting (Claude Desktop)

- **Server fails to connect / `uv` not found:** Claude Desktop may not inherit your full shell `PATH`. Replace `"command": "uv"` in `claude_desktop_config.json` with the full path to the `uv` executable (find it via `where.exe uv` on Windows or `which uv` on macOS).
- **Check MCP server logs:** All logs are written strictly to `stderr` so `stdio` JSON-RPC framing stays clean. Inspect Claude Desktop's server log at:
  - **Windows:** `%APPDATA%\Claude\logs\mcp-server-job-search-server.log`
  - **macOS:** `~/Library/Logs/Claude/mcp-server-job-search-server.log`
- **HTTP `401` / `403` on `search_jobs`:** Confirm you clicked **Subscribe** on the JSearch API in RapidAPI and that `RAPIDAPI_KEY` in `claude_desktop_config.json` (which overrides `.env`) has your real key with no extra quotes or spaces. Fully restart Claude Desktop after editing.
- **HTTP `429` on `search_jobs`:** Your RapidAPI plan quota or per-second rate limit was reached; wait briefly or check your RapidAPI billing/usage dashboard.
- **Code edits not taking effect in Claude Desktop:** Claude Desktop keeps a single long-lived Python server process running—fully quit from the system tray and reopen Claude Desktop after code or config changes.
- **Python / `.venv` errors after a `uv` Python upgrade:** Recreate the local environment with `uv venv --clear --python 3.11 && uv sync`.

---

## Project Documentation

- [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md) — Locked-in architectural decisions and decision log.
- [AGENT.md](AGENT.md) — Engineering invariants, repo layout, and contributor workflow.
- [PROGRESS.md](PROGRESS.md) — Granular milestone tracker.
- [SMOKE_TEST_PLAN.md](SMOKE_TEST_PLAN.md) — End-to-end Claude Desktop verification checklist.
