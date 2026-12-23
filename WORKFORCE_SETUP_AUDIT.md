# Local Windows AI Workforce — Complete Setup & Audit Report

**Workspace root:** `C:\Users\Asus\ClaudeOperator`  
**Audit target date:** 2026-12-03  
**Purpose:** Complete chronological record of everything configured, built, repaired, and discovered during this setup, formatted so **Claude** (`claude` CLI or Claude Desktop) can review every file, config, security boundary, and edge case for mistakes.

---

## Quick Instructions for Claude Review

When asking Claude Code to review this setup from `C:\Users\Asus\ClaudeOperator`, run:

```powershell
cd C:\Users\Asus\ClaudeOperator
claude "Read WORKFORCE_SETUP_AUDIT.md, agents.md, server.py, workforce_mcp.py, workforce/*.py, tests/test_workforce.py, and C:\Users\Asus\.gemini\config\mcp_config.json. Check for bugs, Windows path/locking edge cases, security or autonomy-policy gaps, and missing configurations."
```

---

## 1. Chronological Timeline of Everything Done

### Step 1 — Operating Instructions (`agents.md`)
- Created `C:\Users\Asus\ClaudeOperator\agents.md` (73 lines) defining:
  - Central orchestrator role for a local Windows AI workforce.
  - Core responsibilities (decompose tasks, prefer deterministic Python over LLM calls, cheap/fast models for extraction/classification, advanced reasoning only when justified, local MCP tools, verification before completion).
  - Token efficiency rules (excerpts instead of full documents, caching, no duplicate file reads, batch summarization, bounded concurrency).
  - Agent delegation categories (`Research`, `Document analysis`, `Coding`, `Code review`, `Verification`).
  - Computer operation preference (`Playwright` > accessibility tree > screenshots > Python scripts).
  - Autonomy policy (auto-allowed reads/workspace edits/non-destructive tests vs confirmation required for deletes/overwrites, messaging, purchases, personal forms, security settings, untrusted software, external commands; strict ban on accessing passwords/tokens/private keys/password managers).
  - Concise reporting format.

### Step 2 — Directory Reorganization (User Move + Side Effects)
- Initially, starter files lived in `C:\Users\Asus\ClaudeOperator-Windows11-starter\ClaudeOperator-Windows11\`.
- You moved `.venv`, `server.py`, `requirements.txt`, and `README.md` into `C:\Users\Asus\ClaudeOperator\`.
- **Two side effects occurred from moving the folder:**
  1. `C:\Users\Asus\.gemini\config\mcp_config.json` still pointed `windows-operator` to the old `C:\Users\Asus\ClaudeOperator-Windows11-starter\ClaudeOperator-Windows11\...` paths (which became missing on disk).
  2. `C:\Users\Asus\ClaudeOperator\.venv\pyvenv.cfg` and Windows `.venv\Scripts\*.exe` launchers (such as `pip.exe`) still referenced the old `ClaudeOperator-Windows11-starter\ClaudeOperator-Windows11\.venv` path, causing direct `.venv\Scripts\pip.exe` execution to fail silently with exit code `1`.
- Both side effects were later diagnosed and repaired (see Step 7).

### Step 3 — Official Playwright MCP Server Setup
- Checked Antigravity's Agent Marketplace (`search_marketplace` for `"playwright"`): not present in that catalog.
- Verified local Node.js runtime (`v26.14.0`) and `npx.cmd` (`11.21.3`).
- Observed a Windows-specific shell trap: running bare `npx` in PowerShell invokes `C:\Program Files\nodejs\npx.ps1`, which is blocked by the system's PowerShell script execution policy. Two Node installations also exist on `PATH` (`C:\Program Files\nodejs` `v26.14.0` and `C:\Users\Asus\AppData\Local\Programs\nodejs` `v20.18.0`).
- Pre-cached `@playwright/mcp@latest` (`Version 0.0.86`) via `npx.cmd -y @playwright/mcp@latest --help`.
- Added `"playwright"` to `C:\Users\Asus\.gemini\config\mcp_config.json` using `"command": "npx.cmd"` and `"args": ["-y", "@playwright/mcp@latest"]` so stdio startup never hangs on npm install prompts or `.ps1` execution policy blocks.

### Step 4 — Phase 4: Low-Token Document Intelligence Pipeline
Implemented deterministic local extraction, deduplication, caching, SQLite FTS5 indexing, bounded excerpt retrieval, and optional Gemini Flash structured extraction:
- **`workforce/__init__.py`**: Package root and `get_default_db_path()` (`C:\Users\Asus\ClaudeOperator\data\workforce.db`, overridable via `WORKFORCE_DB_PATH`).
- **`workforce/db.py`**:
  - SQLite connection factory (`_ClosingConnection`) ensuring `with connect(...) as conn:` commits/rolls back **and closes** the file handle on exit (prevents Windows `WinError 32` handle locks and `ResourceWarning`).
  - Sets `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=5000`.
  - Tables: `documents`, `documents_fts` (`FTS5`, `tokenize='unicode61'`, synced automatically via `AFTER INSERT`/`DELETE`/`UPDATE` triggers), `tasks`, and `task_logs`.
- **`workforce/extractors.py`**:
  - Uniform `extract_document()` dispatcher across:
    - **PDF** (`pymupdf` `2.2` — switched from deprecated `fitz` import to `pymupdf` to avoid `FutureWarning`; extracts page text, metadata, and `page.find_tables()` when available).
    - **DOCX** (`python-docx` `1.2.0` — extracts paragraphs, tables, and `core_properties`).
    - **TXT / MD / LOG** (UTF-8 BOM / UTF-8 / cp1252 / latin-1 decoding fallback).
    - **HTML / HTM** (stdlib `html.parser` stripping `<script>`, `<style>`, `<noscript>`, `<svg>` and extracting title, meta tags, visible text, and `<table>` rows).
    - **CSV / TSV** (stdlib `csv` with delimiter sniffing).
  - Chunked SHA-256 hashing (`compute_sha256`).
- **`workforce/index.py`**:
  - `ingest_path`: skips `.venv`, `venv`, `.git`, `__pycache__`, `node_modules`, cache/hidden directories; caches unchanged files by `(source_path, sha256)`; deduplicates identical files across paths using `dedup_of_id` alias rows; preserves canonical text by promoting an alias (`_promote_alias_before_overwrite`) if an existing canonical file is edited.
  - `search_documents`: BM25-ranked FTS5 search (`d.dedup_of_id IS NULL`) returning snippets (`snippet(documents_fts, -1, ...)`) with safe quoted fallback when queries contain punctuation (`C++`, hyphens, etc.).
  - `get_document_excerpt`: resolves deduplicated aliases transparently, returns bounded query-centered excerpts (`max_chars=2500` default), metadata, optional `tables_preview`, and cached Flash findings.
  - `analyze_document_flash`: uses `google-genai` (`3.7.0`) Interactions API with `gemini-3.8-flash`, Pydantic schema `DocumentFindings`, `store=False`, and `GEMINI_API_KEY` / `GOOGLE_API_KEY`. Gracefully returns `{"status": "skipped"}` when no API key is configured, and caches results in SQLite across canonical and alias rows sharing the same `id` / `dedup_of_id`.

### Step 5 — Phase 5: SQLite Background Task Queue
- **`workforce/tasks.py`**:
  - Persists tasks (`TASK-001` display codes) with statuses: `queued`, `running`, `completed`, `scheduled`, `failed`, `cancelled`.
  - Records every transition in `task_logs`.
  - `claim_next_task`: uses `BEGIN IMMEDIATE` atomic transaction enforcing `max_concurrent` per `concurrency_group` across `queued` and due `scheduled` (`next_run_at <= now`) tasks.
  - `run_doc_batch_task`: executes Phase 4 `ingest_path` (plus optional Flash extraction) as a tracked SQLite task.

### Step 6 — CLI, MCP Server (`workforce-intelligence`), Local Device Agents, & Mission Control UI
- **`workforce/cli.py`**: Unified CLI (`python -m workforce.cli`) with `docs`, `tasks`, `dashboard`, and `agents` subcommands.
- **`workforce_mcp.py`**: FastMCP stdio server (`Workforce Intelligence`) exposing **12 tools**:
  1. `ingest_documents`
  2. `search_documents_fts`
  3. `get_document_excerpt_tool`
  4. `get_index_stats`
  5. `analyze_document_with_flash`
  6. `create_workforce_task`
  7. `list_workforce_tasks`
  8. `get_workforce_task`
  9. `claim_next_workforce_task`
  10. `update_workforce_task`
  11. `run_document_batch_task`
  12. `list_device_agents`
- **`workforce/agents.py`**: Read-only local Windows agent discovery (`discover_local_agents`) checking executables, Microsoft Store `LocalAppData\Packages`, IDE extensions, non-secret config folder presence, and safe CLI `--version` / Ollama `127.0.0.1:11434/api/tags` probes — never reading credential or auth files.
- **`workforce/dashboard.py`**: Local `ThreadingHTTPServer` bound to `127.0.0.1:8765` serving the dark **Workforce Mission Control** UI and JSON API (`/`, `/api/status`, `/api/agents`, `/api/docs/*`, `/api/tasks/*`) backed by real SQLite data, real `mcp_config.json` file checks, and real device agents.

### Step 7 — Diagnostics & Fixes for User-Reported UI & IDE Error
- **Screenshot 1 (*Agentic OS / Mission Control* Next.js UI):**
  - Confirmed that screenshot was from an external/reference UI (not generated by `ClaudeOperator`, and no local Next.js server was listening on ports `3000/3001/3002/5173/8000/8080`). Built our own local `Workforce Mission Control` dashboard (`http://127.0.0.1:8765/`) wired to your real SQLite DB, MCP config, and installed device agents.
- **Screenshot 2 (`Python Environments: Failed to initialize environment managers...`):**
  - Diagnosed from `C:\Users\Asus\AppData\Roaming\Antigravity IDE\logs\20261203T021848\window1\exthost\ms-python.vscode-python-envs\Python Environments.log`:
    - `ms-python.python-2026.10.0-win32-x64` (`pet.exe`) rejected the 1-element JSON-RPC `refresh` call (`Array [Null]`) from `ms-python.vscode-python-envs-1.20.1-universal` (`expected struct RefreshOptions with 2 elements`).
  - Added `"python.useEnvironmentsExtension": false` and `"python.defaultInterpreterPath": "C:\\Users\\Asus\\ClaudeOperator\\.venv\\Scripts\\python.exe"` to `C:\Users\Asus\AppData\Roaming\Antigravity IDE\User\settings.json`.
- **Repaired `.venv` & `mcp_config.json`:**
  - Updated `windows-operator` paths in `C:\Users\Asus\.gemini\config\mcp_config.json` to `C:\Users\Asus\ClaudeOperator\.venv\Scripts\python.exe` and `C:\Users\Asus\ClaudeOperator\server.py`.
  - Updated `C:\Users\Asus\ClaudeOperator\.venv\pyvenv.cfg`, reinstalled `pip` (`26.3`) and `mcp[cli]` (`1.30.0`) from `requirements.txt`, and verified `pip check` passed cleanly.

---

## 2. File & Config Inventory

### Project Files (`C:\Users\Asus\ClaudeOperator`)

| File | Purpose | Status |
| :--- | :--- | :--- |
| `agents.md` | Workforce operating instructions & autonomy policy | Created |
| `requirements.txt` | Python dependencies (`mcp[cli]>=1.26,<2`, `pyautogui`, `mss`, `pillow`, `pymupdf`, `python-docx`, `google-genai`, `pydantic`) | Updated |
| `server.py` | Starter `Windows Operator` MCP server (10 GUI/workspace tools) | Existing (untouched) |
| `workforce_mcp.py` | `Workforce Intelligence` MCP server (12 Phase 4/5/Agent tools) | Created |
| `workforce/__init__.py` | Root & SQLite DB path helpers | Created |
| `workforce/db.py` | SQLite WAL + FTS5 schema & closing connection factory | Created |
| `workforce/extractors.py` | PDF, DOCX, TXT, HTML, CSV local extractors + SHA-256 | Created |
| `workforce/index.py` | Ingestion, caching, deduplication, FTS5 search, excerpts, Flash hook | Created |
| `workforce/tasks.py` | SQLite task queue, `task_logs`, atomic concurrency claims | Created |
| `workforce/agents.py` | Read-only local Windows agent discovery | Created |
| `workforce/dashboard.py` | Local Mission Control web UI + REST API (`127.0.0.1:8765`) | Created |
| `workforce/cli.py` | Unified CLI (`docs`, `tasks`, `dashboard`, `agents`) | Created |
| `tests/test_workforce.py` | Unit & integration test suite (9 tests) | Created |
| `data/workforce.db` | Live SQLite database initialized when dashboard `/api/status` ran | Auto-created |
| `WORKFORCE_SETUP_AUDIT.md` | This audit document | Created |

### External User Configuration Files Modified

| File | Change |
| :--- | :--- |
| `C:\Users\Asus\.gemini\config\mcp_config.json` | Fixed `windows-operator` paths; added `playwright` (`npx.cmd -y @playwright/mcp@latest`) and `workforce-intelligence` |
| `C:\Users\Asus\AppData\Roaming\Antigravity IDE\User\settings.json` | Added `"python.useEnvironmentsExtension": false` and `"python.defaultInterpreterPath"` (preserved existing `code-runner` and `clangd` keys) |

---

## 3. Discovered AI Agents on This Device

Verified via `python -m workforce.cli agents list` (`workforce/agents.py`):

| ID | Agent | Kind | Detected Status | Executable / Store Package / Extension | Config Folder(s) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `antigravity` | Antigravity | Orchestrator | `installed` | `Antigravity.exe` & `Antigravity IDE.exe` | `~/.gemini`, `~/.antigravity-ide` |
| `claude-code` | Claude Code | CLI Agent | `installed` (`2.1.296 (Claude Code)`) | `C:\Users\Asus\.local\bin\claude.exe` + `anthropic.claude-code-2.1.330-win32-x64` | `~/.claude` |
| `claude-desktop` | Claude Desktop | Desktop App | `installed` | Store `AnthropicPBC.Claude_fnn82j28hfe8t`, `Claude_pzs8sxrjxfjjc` | `~/.claude` |
| `codex` | OpenAI Codex | Desktop App | `installed` | Store `OpenAI.Codex_2p2nqsd0c76g0` | `~/.codex` |
| `kimi` | Kimi | Desktop App | `installed` | `C:\Users\Asus\AppData\Local\Programs\Kimi\Kimi.exe` | — |
| `cursor` | Cursor | IDE Agent | `installed` | `C:\Users\Asus\AppData\Local\Programs\cursor\Cursor.exe` | `~/.cursor` |
| `ollama` | Ollama | Local LLM | `stopped` (`ollama 0.33.2`, 4 local models) | `C:\Users\Asus\AppData\Local\Programs\Ollama\ollama.exe` | `~/.ollama` |
| `copilot` | GitHub Copilot | IDE Agent | `configured` (VS Code shim; CLI not installed) | `...\copilot-shim\copilot.EXE` | `~/.copilot` |
| `perplexity` | Perplexity | Desktop App | `installed` | Store `PerplexityAI.PerplexityApp_3jh4kjrg4dzr2` | `~/.perplexity` |
| `replit` | Replit Desktop | Desktop App | `installed` | `C:\Users\Asus\AppData\Local\Programs\@replitdesktop\Replit.exe` | — |

---

## 4. Verification Results (Observed After Final Code Edits)

- **Unit & Integration Suite (`tests/test_workforce.py`)**:
  - Command: `C:\Users\Asus\ClaudeOperator\.venv\Scripts\python.exe -W default -m unittest discover -s tests -v`
  - Result: **9/9 tests passed** in `8.520s` (exit code `0`, zero warnings).
  - Scope note: `test_phase4_flash_mocked_and_cached` mocks `google.genai.Client`; all PDF/DOCX/TXT/HTML/CSV extraction, SHA-256 caching/deduplication, SQLite FTS5 search, CLI, SQLite task concurrency caps, HTTP dashboard API, and agent discovery tests ran against real implementations.
- **Dependency Integrity**:
  - `C:\Users\Asus\ClaudeOperator\.venv\Scripts\pip.exe --version` -> `pip 26.3` (repaired launcher works).
  - `pip check` -> `No broken requirements found.` (`mcp==1.30.0`, `pymupdf==2.2`, `python-docx==1.2.0`, `google-genai==3.7.0`, `pydantic==2.14.4`).
- **Live MCP Stdio Handshakes** (using exact `mcp_config.json` entries):
  - `windows-operator`: `Windows Operator` `1.30.0`, `10` tools.
  - `playwright`: `Playwright` `1.66.0-alpha-2026-11-18`, `25` tools.
  - `workforce-intelligence`: `Workforce Intelligence` `1.30.0`, `12` tools.
- **Live Mission Control Dashboard**:
  - Daemon started on `http://127.0.0.1:8765/`.
  - `GET /api/agents` returned HTTP `200 OK` with all 10 detected local agents.

---

## 5. Checklist of Items for Claude to Audit & Potential Gaps

1. **Claude Desktop / Claude Code MCP registration:**
   - The 3 MCP servers (`windows-operator`, `playwright`, `workforce-intelligence`) are registered in **Antigravity's** `C:\Users\Asus\.gemini\config\mcp_config.json`.
   - Store-installed **Claude Desktop** does not yet have `C:\Users\Asus\AppData\Local\Packages\AnthropicPBC.Claude_fnn82j28hfe8t\LocalCache\Roaming\Claude\claude_desktop_config.json`, and **Claude Code** (`~/.claude.json`) was not modified. Decide whether you want Claude Desktop / Claude Code to share these MCP servers too.
2. **File-path boundary between `server.py` and `workforce_mcp.py`:**
   - `server.py` confines `read_workspace_file` / `write_workspace_file` to `~/ClaudeOperator/workspace`.
   - Document ingestion and Mission Control browsing are now confined to the user's `Desktop` and `Downloads`. The Workforce MCP server exposes `list_allowed_documents` and `ingest_allowed_document` for that scope; absolute-path ingestion is also checked against the same allowlist.
3. **Localhost Dashboard (`127.0.0.1:8765`) security:**
   - `workforce/dashboard.py` binds strictly to `127.0.0.1`, escapes dynamic text via DOM `textContent`, and caps request bodies at 1 MB.
   - However, its `POST` endpoints (`/api/docs/ingest`, `/api/tasks`, `/api/tasks/claim`, `/api/tasks/<id>/status`) do not currently validate an `Origin` header or local CSRF token. Claude should review whether adding a `Host`/`Origin` check (`127.0.0.1` / `localhost`) or local session token is advisable if untrusted sites are open in the browser.
4. **Flash API key unset:**
   - `GEMINI_API_KEY` / `GOOGLE_API_KEY` is currently unset in the environment, so `analyze_document_flash` safely skips while local extraction and FTS5 remain operational.
5. **Leftover starter directories:**
   - `C:\Users\Asus\ClaudeOperator-Windows11-starter` and empty `C:\Users\Asus\ClaudeOperator\ClaudeOperator-Windows11` remain on disk from when files were moved; there may also be legacy Python processes from the earlier starter path still running until reboot or process cleanup.
6. **Moved `.venv` executables:**
   - Although `pyvenv.cfg` and `pip.exe` were repaired in place, other console scripts inside `.venv\Scripts\` (such as `uvicorn.exe` or `typer.exe`) created before moving `.venv` were not individually re-installed; running modules via `.venv\Scripts\python.exe -m ...` avoids any launcher issue, or recreating `.venv` cleanly when no MCP process holds `python.exe` eliminates all residual paths.
7. **Dashboard persistence across reboots:**
   - `workforce dashboard` currently runs on demand (or as a session background daemon on port `8765`); it is not installed as a Windows Scheduled Task / startup item.
