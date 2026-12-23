# GOAL: my own "computer use" tool
An agent that looks at the screen, decides the next step, does it, checks the result, and repeats until the task is done - using free local models first, with safety on.

    Task -> [screenshot + (optional) window/UI info] -> vision model -> ONE action as JSON
         -> safety gate -> execute (click/type/key/scroll/open) -> screenshot again -> repeat -> done/fail

## Already built (don't redo)
- [x] Hands: screenshot, click, type, keys, scroll, open browser (server.py)
- [x] Safety: kill switch, approvals for risky actions, action log, rate limit, Safety tab
- [x] Task queue + worker + limits (steps/retries/timeout) + STOP file
- [x] Router: local Ollama first, Gemini Flash fallback, daily token cap
- [x] Dashboard, backup, autostart, README, tests (21 passing)

## Phase A - The loop (the actual computer-use brain)  <- DO THIS NEXT
- [ ] A1. Pull a local vision model that fits 8 GB VRAM: `ollama pull qwen2.5vl:7b` and test it on one screenshot ("what do you see?")
- [ ] A2. `workforce/vision.py`: send screenshot (downscaled to ~1280px) to Ollama vision; Gemini Flash vision as fallback
- [ ] A3. Action format: model must answer ONLY JSON, e.g. {"action":"click","x":..,"y":..} | type | key | scroll | open_url | wait | done | fail. Validate it; reject anything else
- [ ] A4. Coordinate handling: model coords -> real screen coords (scale factor + Windows display scaling), clamp to the screen
- [ ] A5. `workforce/computer_agent.py`: the loop (screenshot -> ask -> gate -> act -> repeat). Max steps (e.g. 25), per-step timeout, stop if the screen doesn't change 3 times in a row
- [ ] A6. Run actions through safety.gate (approvals/kill switch/log) - same path as server.py, no bypass
- [ ] A7. New task type `computer` in the worker: payload {goal, max_steps}; result = steps taken + final status + last screenshot path
- [ ] A8. Save each step's screenshot + action to data/runs/<task>/ so you can replay what it did
- [ ] A9. Dashboard: "Computer" tab - live last screenshot, step list, STOP button, start-a-goal box

## Phase B - Make it reliable (this is what separates a toy from a tool)
- [ ] B1. Add Windows UI Automation (pywinauto): list windows + buttons/fields by name. Model clicks "Save" by name, not by guessing pixels (cheaper, far more accurate)
- [ ] B2. Extra actions: focus window by title, right-click, double-click, drag, select-all, hotkeys needed for real work
- [ ] B3. Verify after each action ("did the screen change the way I expected?") and retry/replan once if not
- [ ] B4. Zoom/crop step for small UI elements (send a cropped region at higher resolution)
- [ ] B5. Tell the model the screen size, DPI scale and which window is focused every step
- [ ] B6. Keep context small: send only the latest screenshot + a short list of past actions (token saving)
- [ ] B7. Escalate: if the local model fails the same step twice, try Gemini Flash vision; never loop forever

## Phase C - Test it on real tasks (start easy)
- [ ] C1. Task: open Notepad, type a line, save to workspace
- [ ] C2. Task: open a website, search, read the first result title
- [ ] C3. Task: open File Explorer, find a file in workspace, open it
- [ ] C4. Task that should be BLOCKED: type "delete" -> approval appears in Safety tab -> deny -> agent stops cleanly
- [ ] C5. Write down success rate per task; fix the top failure each round

## Phase D - Plug in Antigravity (optional operator)
- [ ] D1. Confirm both MCP servers show up in Antigravity (needs your screen)
- [ ] D2. MCP tool `run_computer_task(goal)` so Antigravity just hands over a goal and gets the result, instead of burning tokens clicking itself
- [ ] D3. Verify OpenCode package (`@opencode/cli` vs `opencode-ai`), add an adapter if useful

## Phase E - Polish
- [ ] E1. Hotkey kill switch (e.g. Ctrl+Alt+Q) that works even if the dashboard is closed
- [ ] E2. Run `Install Autostart.bat` once
- [ ] E3. GEMINI_API_KEY set (free, Flash only) for the fallback
- [ ] E4. Update README with the computer-agent usage

## Rules so we don't go off track
- Everything above serves ONE goal: screenshot -> decide -> act -> check -> repeat.
- No new agents/tools/dashboards until Phase A works end to end.
- Every new action goes through the safety gate.
