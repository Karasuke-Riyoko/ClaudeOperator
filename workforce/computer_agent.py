"""The computer-use loop: screenshot -> vision model -> ONE action -> safety gate -> act -> repeat.

Every step's screenshot and action are saved to data/runs/<run_id>/ so you can replay what it did.
Stops on: done/fail, max_steps, kill switch, screen unchanged 3 times, or an approval that isn't given.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from workforce import DEFAULT_DATA_DIR
from workforce.hands import act, screenshot_png
from workforce.safety import is_stopped

RUNS_DIR = DEFAULT_DATA_DIR / "runs"
MAX_SIDE = 1280           # screenshots are downscaled to this for the model (saves tokens/VRAM)
APPROVAL_WAIT_S = 180     # how long to wait for you to press Approve in the dashboard


def _approval_status(approval_id: int) -> str:
    from workforce.db import connect
    with connect() as conn:
        row = conn.execute("SELECT status FROM approvals WHERE id=?", (approval_id,)).fetchone()
    return row["status"] if row else "missing"


def _foreground_window() -> int:
    from ctypes import WinDLL, wintypes

    get_window = WinDLL("user32").GetForegroundWindow
    get_window.restype = wintypes.HWND
    return get_window() or 0


def _empty_notepad_target(window: int):
    """Identify a focused, empty native editor for the supervised first-write recipe."""
    import ctypes
    from ctypes import wintypes as wt
    import win32gui
    import win32process

    if not win32gui.IsWindow(window) or win32gui.GetClassName(window) != "Notepad":
        return None
    class GuiThreadInfo(ctypes.Structure):
        _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD)] + [
            (name, wt.HWND) for name in ("active", "focus", "capture", "menu", "move", "caret")
        ] + [("rect", wt.RECT)]
    info = GuiThreadInfo()
    info.size = ctypes.sizeof(info)
    thread, pid = win32process.GetWindowThreadProcessId(window)
    if not ctypes.windll.user32.GetGUIThreadInfo(thread, ctypes.byref(info)):
        return None
    editor = info.focus
    if info.active == window and editor and win32gui.GetClassName(editor) == "InputSiteWindowClass":
        candidates = []
        win32gui.EnumChildWindows(window, lambda child, _: candidates.append(child), None)
        visible = [child for child in candidates if win32gui.IsWindowVisible(child)
                   and win32gui.GetClassName(child).lower() == "richeditd2dpt"]
        if len(visible) != 1:
            return None
        editor = visible[0]
    if (info.active != window or not editor or not win32gui.IsChild(window, editor)
            or win32gui.GetClassName(editor).lower() not in {"edit", "richeditd2dpt", "richedit50w"}
            or win32gui.SendMessage(editor, 14, 0, 0) != 0):
        return None
    return pid, window, editor, win32gui.GetWindowText(window)


def run_goal(goal: str, max_steps: int = 25, task_id: int | None = None,
             on_step: Callable[[dict[str, Any]], None] | None = None,
             deadline: float | None = None,
             verify_goal: Callable[[], bool] | None = None, notepad_target=None) -> dict[str, Any]:
    from PIL import Image
    import io

    from workforce.vision import next_action

    run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:12]}"
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {"run_id": run_id, "goal": goal, "task_id": task_id, "status": "running",
                            "started": datetime.now().isoformat(timespec="seconds"), "steps": []}
    history: list[str] = []
    same_count, last_hash, local_fails = 0, "", 0

    def save() -> None:
        temporary = run_dir / "run.json.tmp"
        temporary.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        temporary.replace(run_dir / "run.json")

    def finish(status: str, why: str) -> dict[str, Any]:
        meta.update(status=status, result=why, ended=datetime.now().isoformat(timespec="seconds"))
        save()
        return meta

    def stop_reason() -> str | None:
        if is_stopped():
            return "kill switch is ON"
        if deadline is not None and time.monotonic() >= deadline:
            return "computer task deadline reached"
        return None

    save()
    max_steps = max(1, min(max_steps, 25))
    for step in range(1, max_steps + 1):
        if reason := stop_reason():
            return finish("stopped", reason)
        try:
            target_window = _foreground_window()
            original_editor = _empty_notepad_target(target_window)
            if notepad_target and original_editor != notepad_target:
                return finish("stopped", "Scratch Notepad editor lost focus")
            png, scale = screenshot_png(MAX_SIDE)
        except Exception as exc:
            return finish("failed", f"screenshot error: {exc}")
        shot_name = f"step_{step:02d}.png"
        (run_dir / shot_name).write_bytes(png)
        w, h = Image.open(io.BytesIO(png)).size

        digest = hashlib.md5(png).hexdigest()
        same_count = same_count + 1 if digest == last_hash else 0
        last_hash = digest
        if same_count >= 3:
            return finish("failed", "screen did not change for 3 steps - stuck")

        try:
            action = next_action(goal, png, (w, h), history, task_id=task_id, skip_local=local_fails >= 2,
                                 local_only=bool(notepad_target))
            if notepad_target and (action["action"] != "type" or action.get("text") != "hi"):
                return finish("failed", "Pilot requires the single action type hi")
        except Exception as exc:
            if reason := stop_reason():
                return finish("stopped", reason)
            return finish("failed", f"model error: {exc}")
        if reason := stop_reason():
            return finish("stopped", reason)

        rec: dict[str, Any] = {"step": step, "screenshot": shot_name,
                               "action": {k: v for k, v in action.items() if not k.startswith("_")},
                               "model": f"{action['_provider']}:{action['_model']}"}
        if action["action"] in {"done", "fail"}:
            rec["result"] = action.get("why", "")
            meta["steps"].append(rec)
            if on_step:
                on_step(rec)
            if action["action"] == "done" and verify_goal and not verify_goal():
                return finish("failed", "claimed completion failed the goal readback")
            return finish("completed" if action["action"] == "done" else "failed", action.get("why", ""))

        if not target_window or _foreground_window() != target_window:
            return finish("stopped", "foreground window changed while planning")
        try:
            out = act(action, task_id=task_id, scale=scale)
        except Exception as exc:
            return finish("failed", f"input error: {exc}")
        if not out["ok"] and out.get("approval_id"):
            # Risky action: wait for you to Approve / Deny it in the dashboard Safety tab.
            aid = out["approval_id"]
            rec["waiting_approval"] = aid
            meta["steps"].append(rec)
            save()
            approval_deadline = time.monotonic() + APPROVAL_WAIT_S
            status = "pending"
            while time.monotonic() < approval_deadline and not stop_reason():
                status = _approval_status(aid)
                if status != "pending":
                    break
                time.sleep(2)
            if reason := stop_reason():
                return finish("stopped", reason)
            if status != "approved":
                return finish("stopped", f"action needed approval #{aid} and it was {status if status != 'pending' else 'not answered'}")
            try:
                if original_editor and action["action"] == "type":
                    rec["approval_state"] = "Return focus to the original empty Notepad editor"
                    save()
                    while ((_foreground_window() != target_window or
                            _empty_notepad_target(target_window) != original_editor) and not stop_reason()
                           and time.monotonic() < approval_deadline):
                        time.sleep(0.1)
                    unchanged = (_foreground_window() == target_window
                                 and _empty_notepad_target(target_window) == original_editor)
                else:
                    unchanged = _foreground_window() == target_window and screenshot_png(MAX_SIDE)[0] == png
                if not unchanged:
                    return finish("stopped", "desktop changed since the action was proposed")
                if reason := stop_reason():
                    return finish("stopped", reason)
                if original_editor and action["action"] == "type":
                    def write_to_editor(text):
                        import win32gui
                        if stop_reason() or _empty_notepad_target(_foreground_window()) != original_editor:
                            raise RuntimeError("original Notepad editor is no longer available")
                        win32gui.SendMessage(original_editor[2], 0x00C2, 1, text)  # EM_REPLACESEL
                    out = act(action, approval_id=aid, task_id=task_id, scale=scale, type_writer=write_to_editor)
                else:
                    out = act(action, approval_id=aid, task_id=task_id, scale=scale)
            except Exception as exc:
                return finish("failed", f"input error: {exc}")
            meta["steps"].pop()

        rec["result"] = out["message"]
        meta["steps"].append(rec)
        save()
        if on_step:
            on_step(rec)
        if out["ok"]:
            if verify_goal and verify_goal():
                return finish("completed", "goal verified by readback")
            history.append(f"{action['action']} {json.dumps({k: v for k, v in rec['action'].items() if k != 'why'})} -> ok")
            local_fails = 0
        else:
            history.append(f"{action['action']} -> REJECTED: {out['message'][:120]}")
            if action["_provider"] == "ollama":
                local_fails += 1   # after 2 bad local steps in a row, escalate to Gemini (B7)
        time.sleep(0.8)  # let the screen settle
    return finish("failed", f"reached max_steps ({max_steps})")


def list_runs(limit: int = 20) -> list[dict[str, Any]]:
    if not RUNS_DIR.exists():
        return []
    out = []
    for d in sorted(RUNS_DIR.iterdir(), reverse=True)[:limit]:
        f = d / "run.json"
        if f.exists():
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
                out.append({k: m.get(k) for k in ("run_id", "goal", "status", "result", "started")} | {"steps": len(m.get("steps", []))})
            except Exception:
                pass
    return out


def get_run(run_id: str) -> dict[str, Any]:
    d = (RUNS_DIR / run_id).resolve()
    if d.parent != RUNS_DIR.resolve():
        raise ValueError("bad run id")
    return json.loads((d / "run.json").read_text(encoding="utf-8"))


def run_file(run_id: str, name: str) -> Path:
    directory = (RUNS_DIR / run_id).resolve()
    p = (directory / name).resolve()
    if (directory.parent != RUNS_DIR.resolve() or p.parent != directory
            or p.suffix != ".png" or not p.is_file()):
        raise FileNotFoundError(name)
    return p
