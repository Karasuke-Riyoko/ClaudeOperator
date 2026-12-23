# Workforce OS - local AI workforce

Antigravity (or any MCP client) plans. A local worker runs tasks. A free local model (Ollama, on your GPU) does the work first; Gemini Flash is the cheap fallback. PC-control tools act, behind a safety layer.

## Start
- Double-click **Start Workforce OS.bat** (Desktop or this folder). It backs up the database, starts the worker, and opens the dashboard at http://127.0.0.1:8765/.
- Run **Install Autostart.bat** once if you want the worker + dashboard to start at every login (minimized, no browser popup). Remove with `schtasks /Delete /TN WorkforceOS /F`.

## Add a task (PowerShell/cmd, from this folder; use `.venv\Scripts\python.exe -m workforce.cli ...`)
    tasks add "Title" --type general --description "What to do"
    tasks add "Rate it" --type research --payload "{\"goal\":\"Rate this\",\"doc_query\":\"caching\",\"json_keys\":[\"score\",\"why\"]}"
    worker --once          # run one task now
    worker                 # keep running
    usage                  # today's cloud tokens and remaining cap
    backup                 # copy the database (keeps newest 10)

Task types: general, research, code_review, monitor (prompt tasks), doc_batch (index a folder).
Short-brief payload fields: `goal`, `doc_query` (attach only short search excerpts), `max_docs`, `max_chars`, `json_keys` (forces strict JSON; the router escalates if the local answer is not valid).

## Models
Local first: code_review -> coding-7b-qwen2.5-coder, research/general -> general-7b-qwen2.5, monitor -> fast-3b-llama3.2 (also reasoning, writing, vision), all from the "ai work" Ollama library. Then Gemini Flash (needs GEMINI_API_KEY; capped at 200,000 tokens/day, change with WORKFORCE_DAILY_TOKEN_CAP). Override a model with WORKFORCE_MODEL_<TYPE> (e.g. WORKFORCE_MODEL_RESEARCH).

## Safety (PC control)
- **STOP** button in the dashboard Safety tab (or create `data\STOP`): stops the worker and blocks every click/type/key/screenshot until Resume.
- Risky actions (delete/win/ctrl+x keys, text with words like delete/pay/send/install/password, banking/login-looking URLs) are blocked until you press **Approve** in the Safety tab. An approval works once, for that exact action, for 10 minutes. The agent then repeats the call with `approval_id=N`.
- Every action (allowed or blocked) is logged and shown in the Safety tab. More than 60 actions/minute is blocked.
- Strict mode: set `WORKFORCE_CONFIRM=all` to require approval for every click/type/key/open.
- Also: moving the mouse to the top-left corner aborts PyAutoGUI.

## Antigravity
Paste `antigravity_mcp_config.json` into Antigravity's MCP settings, restart it, and check that both servers (Windows Operator, Workforce) list their tools. `ANTIGRAVITY_SETUP_PROMPT.md` has a ready prompt.

## Local documents
AI document access is restricted to `Desktop` and `Downloads`. In Mission Control's **Document Pipeline**, browse either folder, choose a supported PDF/DOCX/TXT/HTML/CSV file, and index it locally. MCP clients can use `list_allowed_documents` and `ingest_allowed_document` to find and index files within the same two folders, then search or request bounded excerpts. Paths outside these folders are rejected.

Indexing reads files into the local SQLite document index; it does not attach a file to an arbitrary third-party chat. For an actual chat attachment, open the target app and use its file picker, with the file and destination reviewed before upload.

## Tests
`.venv\Scripts\python.exe -m unittest discover -s tests`

## Eyes + Hands (any AI can see and use this PC)
- `workforce/hands.py`: screenshot and actions, always through `safety.gate`
- `workforce/vision.py`: local Ollama vision model first, Gemini Flash fallback; JSON actions are validated
- `workforce/computer_agent.py`: the loop. Each run is saved in `data/runs/`. `cli computer "goal"` or a `computer` task type
- `workforce/bridge.py`: HTTP API on :8770 for ANY AI tool (token in `data/bridge_token.txt`)
- `workforce/setup_wizard.py`: AI workplace check (`Setup AI Workplace.bat`)
- See ANY_AI_SETUP.md
