# Give ANY AI eyes and hands on this PC

Three ways in. All of them go through the same safety layer: the kill switch, approvals in Mission Control, the 60 actions/min limit and the action log.

## 1. MCP apps (Claude Desktop, Cursor, Antigravity, LM Studio, Windsurf...)
Paste into the app's MCP config:
```json
{"mcpServers": {
  "claude-operator": {"command": "C:\\Users\\Asus\\ClaudeOperator\\.venv\\Scripts\\python.exe",
                      "args": ["C:\\Users\\Asus\\ClaudeOperator\\server.py"]},
  "ai-workforce":    {"command": "C:\\Users\\Asus\\ClaudeOperator\\.venv\\Scripts\\python.exe",
                      "args": ["C:\\Users\\Asus\\ClaudeOperator\\workforce_mcp.py"]}
}}
```

## 2. Anything else: the HTTP bridge (free web AIs via scripts, Open WebUI, n8n, local LLM agents)
1. Double-click **Start Eyes and Hands Bridge.bat**. It serves http://127.0.0.1:8770
2. Your token is in `data\bridge_token.txt`
3. Open http://127.0.0.1:8770/ and paste that text, with your token, into the AI as its instructions
4. For tools that import "actions" or OpenAPI (Open WebUI tools, custom GPT-style actions on a local runner), use http://127.0.0.1:8770/openapi.json

Quick test (PowerShell):
```powershell
$t = Get-Content data\bridge_token.txt
Invoke-RestMethod http://127.0.0.1:8770/screen -Headers @{ "X-Token" = $t }
Invoke-RestMethod http://127.0.0.1:8770/act -Method Post -Headers @{ "X-Token" = $t } -ContentType application/json -Body '{"action":"key","key":"win"}'
```
(`win` is a risky key, so it asks for approval in the dashboard first. That's expected.)

## 3. No smart AI at all: the built-in local agent
The worker has its own vision loop. It uses the local vision model in Ollama for free and falls back to Gemini Flash.
```
.venv\Scripts\python.exe -m workforce.cli computer "open notepad and type hello"
```
Or POST /goal to the bridge. Every step's screenshot and action is saved in `data\runs\<run>\`.

## Safety (unchanged, can't be bypassed)
- STOP: press Stop in the Mission Control Safety tab (or create `data\STOP`). Every action is then refused.
- Moving the mouse into the top-left corner aborts pyautogui instantly.
- Risky typing, URLs or keys wait for your Approve click. Set `WORKFORCE_CONFIRM=all` to approve every single action.
- Never let it type passwords or payment details. The vision prompt tells the model to "fail" instead.

## Setting up the workplace
Double-click **Setup AI Workplace.bat**. It checks the .venv, packages, Ollama and each model, your `ai work` services (voice :7860, media :7861, ComfyUI :8188), the Gemini key, the dashboard and the bridge, then writes `data\setup_report.md` with the fix for each missing piece.
