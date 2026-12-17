# Claude Desktop End-to-End Smoke Test Plan — Job Search MCP Server

Use this checklist to verify the live end-to-end integration of `job-search-server` inside **Claude Desktop** with a real RapidAPI JSearch key, local SQLite database, and real local PDF resumes.

---

## 0. Prerequisites & Configuration

1. Confirm at least one real `.pdf` resume exists directly inside your `RESUME_DIR` (e.g., `data/resumes/`).
2. Add the `job-search-server` entry from [README.md](README.md) to your Claude Desktop config:
   - **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
   - **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
3. Verify the `env` block contains a valid `RAPIDAPI_KEY`, `JSEARCH_HOST` (`jsearch.p.rapidapi.com`), absolute `RESUME_DIR`, absolute `JOB_DB_PATH`, and `LOG_LEVEL` (`INFO`).
4. **Fully quit and restart Claude Desktop** (on Windows, exit from the system tray so the background process reloads the config).

---

## 1. Server Connection & Capability Discovery

- [x] Open a new chat in Claude Desktop and open the **MCP / Connectors** menu.
- [x] Confirm **`job-search-server`** shows as **Connected** with no startup errors.
- [x] Confirm all **8 tools** are visible: `search_jobs`, `save_jobs`, `list_resumes`, `read_resume`, `list_sessions`, `get_session`, `list_saved_jobs`, `get_saved_job`.
- [x] Confirm all **3 prompts** are visible in the prompt/attachment picker: `job_market_analysis`, `personalized_job_recommender`, `create_match_report`.

---

## 2. Live Search & Selective Save Flow (`search_jobs` → `save_jobs`)

### 2A. Live Search (No Auto-Save)
**Prompt to send in Claude Desktop:**
> Search for remote Python Engineer jobs posted this week in the US using `search_jobs` (1 page). Do not save anything yet.

**Verify:**
- [x] Claude calls `search_jobs` and returns concise summaries (title, company, location, remote flag, salary if disclosed, apply URL, short snippet) plus a temporary `search_id`.
- [x] Ask: *"Check `jobs://sessions`—did that search get saved?"* → Confirm **no new session** was auto-created by `search_jobs`.

### 2B. Selective Save
**Prompt to send:**
> Save the top 2 jobs from that search with notes "Claude Desktop smoke test session 1".

**Verify:**
- [x] Claude calls `save_jobs` passing the `search_id` and the 2 chosen `external_id` values.
- [x] Response reports `saved_count: 2`, `created_jobs_count: 2`, `updated_jobs_count: 0`, a numeric `session_id`, and 2 database `job_ids`.
- [x] Note down `session_id` and one database `job_id` for Tests 4 and 7.

### 2C. Deduplication Across Sessions
**Prompt to send:**
> Run another `search_jobs` for the same query, then save 1 job that was already in session 1 plus 1 brand-new job with notes "Smoke test dedup check".

**Verify:**
- [x] `save_jobs` creates a new `session_id` and reports `created_jobs_count: 1` and `updated_jobs_count: 1`.
- [x] Calling `get_saved_job` (or reading `jobs://saved/{overlapping_job_id}`) lists **both** session IDs in `session_ids`.

---

## 3. Resume Discovery & Reading (`list_resumes` / `read_resume` & `resumes://`)

**Prompt to send:**
> List all my available resumes using `list_resumes`, then read my first resume using `read_resume` and summarize my top skills and most recent role.

**Verify:**
- [x] `list_resumes` returns your real `.pdf` files with `filename`, `last_modified`, `size_bytes`, and `resumes://{filename}` URIs (ignoring any non-PDF files or subfolders).
- [x] `read_resume` returns clean structured Markdown matching your actual PDF content.
- [x] *(Error check)* Ask Claude to call `read_resume` for `does_not_exist.pdf` → returns a clean not-found error referencing `list_resumes` without crashing the server.

---

## 4. Saved Jobs Reading & Tiered Detail (`list_sessions`, `get_session`, `list_saved_jobs`, `get_saved_job`)

**Prompt to send:**
> Call `list_sessions`, `get_session` (first with `include_full_descriptions=false`, then `include_full_descriptions=true`), `list_saved_jobs`, and `get_saved_job` for the session and job we just saved, and confirm whether descriptions are summarized vs. full on each.

**Verify:**
- [x] `list_sessions` lists sessions newest-first with accurate `job_count` and `notes`.
- [x] `get_session(..., include_full_descriptions=false)` and `list_saved_jobs` return concise summaries (`description_snippet` ≤ 300 chars, no full `description`).
- [x] `get_session(..., include_full_descriptions=true)` and `get_saved_job` return complete, unclipped job descriptions.
- [x] `get_saved_job` includes the `session_ids` array linking back to saved sessions.

---

## 5. Prompt 1 — `job_market_analysis`

Test all 3 branches from the Claude Desktop prompt picker:

1. **Omitted arguments** (leave `session_id`, `role`, `location`, `remote_only` blank):
   - [x] Claude shows the lightweight `jobs://sessions` list and asks whether to analyze a saved session or a specific role + location/remote.
2. **Saved session (`session_id = "latest"`):**
   - [x] Prompt directly embeds the latest session's full jobs and produces all **6 sections**:
     1. Market Overview & Sample Size
     2. Top Technical & Domain Skills (Must-Have vs. Nice-to-Have)
     3. Seniority & Experience Expectations
     4. Compensation Trends (no fabricated salaries)
     5. Work Arrangement Split & Notable Employers
     6. Key Takeaways & Positioning Advice
3. **Role + location (`role = "Bioinformatics Engineer"`, `location = "remote"`):**
   - [x] Claude checks existing sessions or runs `search_jobs` with `remote_only=true` and outputs the same 6 sections grounded in live results.

---

## 6. Prompt 2 — `personalized_job_recommender`

1. **Omitted `session_id`** (`resume_filename = "<your_resume>.pdf"`, leave `session_id` blank):
   - [x] Prompt embeds your resume Markdown + `jobs://sessions` list and asks which saved session to recommend from.
2. **With `session_id = "latest"`** (`resume_filename = "<your_resume>.pdf"`, `session_id = "latest"`, `top_n = "3"`, `preferences = "Remote preferred"`):
   - [x] Produces all **4 sections** grounded in your actual resume and saved jobs:
     1. Candidate Profile Snapshot
     2. Top 3 Ranked Recommendations (Fit Rating, Why It Fits, Key Gaps/Trade-offs, Location/Salary check, Apply URL)
     3. Stretch Opportunities
     4. Suggested Next `search_jobs` Queries

---

## 7. Prompt 3 — `create_match_report`

1. **Valid inputs** (`resume_filename = "<your_resume>.pdf"`, `job_id = "<saved_job_id>"`):
   - [x] Produces all **6 sections**:
     1. Overall Match Score / Tier & Executive Verdict
     2. Requirements Checklist Table (`Requirement` | `Met / Partial / Missing` | `Evidence from Resume`)
     3. Top Strengths to Highlight
     4. Skill / Experience Gaps & Mitigation
     5. Grounded Resume Tailoring Tips (**spot-check:** zero fabricated tools, metrics, titles, or experience!)
     6. Likely Interview Questions & Talking Points
2. **Error recovery check** (`resume_filename = "<your_resume>.pdf"`, `job_id = "99999"`):
   - [x] Renders a graceful guidance message showing the missing job ID and listing available saved jobs from `jobs://saved`.

---

## 8. Persistence Across Restart

- [x] Quit and reopen Claude Desktop.
- [x] In a new chat, ask: *"List my saved job search sessions using `list_sessions`."*
- [x] Confirm the sessions and jobs saved in Test 2 persist cleanly from SQLite (`data/sqlite_db/jobs.db`).

---

## Troubleshooting Quick Reference

- **Server fails to start in Claude Desktop:** Check Claude Desktop MCP logs:
  - **Windows:** `%APPDATA%\Claude\logs\mcp-server-job-search-server.log`
  - **macOS:** `~/Library/Logs/Claude/mcp-server-job-search-server.log`
- **Verify `uv` is on PATH:** If Claude Desktop cannot find `uv`, replace `"command": "uv"` in `claude_desktop_config.json` with the full path to `uv.exe` (find via `where.exe uv` in PowerShell).
- **JSON-RPC framing errors:** Confirm no `print()` calls or stdout log handlers exist; all logs should appear only in `mcp-server-job-search-server.log` (`stderr`).

---

## Final Sign-Off

Once Tests 1–8 pass:
- [x] Check off the final Claude Desktop smoke test item in [PROGRESS.md](PROGRESS.md).
