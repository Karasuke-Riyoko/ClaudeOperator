"""Eyes + hands shared by the computer-use agent and the universal bridge.

Every input action goes through safety.gate (kill switch, approvals, rate limit, log) -
exactly the same path as server.py. Nothing here bypasses it.
"""

from __future__ import annotations

import io
import time
import webbrowser
from typing import Any
from urllib.parse import urlparse

from workforce.safety import gate, is_stopped

ALLOWED_KEYS = {
    "enter", "esc", "tab", "space", "backspace", "delete", "up", "down", "left", "right", "home", "end",
    "pageup", "pagedown", "f5", "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+a", "ctrl+s", "ctrl+z", "ctrl+f",
    "ctrl+t", "ctrl+w", "ctrl+l", "ctrl+shift+s", "alt+tab", "alt+f4", "win",
}
ACTIONS = {"click", "double_click", "right_click", "type", "key", "scroll", "open_url", "wait", "done", "fail"}


def _gui():
    import pyautogui
    pyautogui.FAILSAFE = True  # mouse to top-left corner aborts
    pyautogui.PAUSE = 0.2
    return pyautogui


def screen_size() -> dict[str, int]:
    import mss
    with mss.mss() as sct:
        m = sct.monitors[1]
        return {"width": m["width"], "height": m["height"]}


def screenshot_png(max_side: int = 0) -> tuple[bytes, float]:
    """Return (png_bytes, scale). scale = real_px / image_px, so image coords * scale = screen coords."""
    if is_stopped():
        raise RuntimeError("Kill switch is ON. Press Resume in the dashboard Safety tab.")
    import mss
    from PIL import Image
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[1])
        img = Image.frombytes("RGB", shot.size, shot.rgb)
    scale = 1.0
    if max_side and max(img.size) > max_side:
        scale = max(img.size) / max_side
        img = img.resize((round(img.width / scale), round(img.height / scale)))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), scale


def validate(action: dict[str, Any]) -> str | None:
    """Return an error string if the action is malformed, else None."""
    a = action.get("action")
    if a not in ACTIONS:
        return f"unknown action '{a}'. Use one of: {', '.join(sorted(ACTIONS))}"
    if a in {"click", "double_click", "right_click"}:
        try:
            int(action["x"]), int(action["y"])
        except Exception:
            return f"{a} needs integer x and y"
    if a == "type" and not isinstance(action.get("text"), str):
        return "type needs text"
    if a == "type" and len(action["text"]) > 500:
        return "text longer than 500 characters"
    if a == "key" and str(action.get("key", "")).lower().strip() not in ALLOWED_KEYS:
        return f"key not allowed. Allowed: {', '.join(sorted(ALLOWED_KEYS))}"
    if a == "scroll" and action.get("direction") not in {"up", "down"}:
        return "scroll needs direction up or down"
    if a == "open_url":
        p = urlparse(str(action.get("url", "")))
        if p.scheme not in {"http", "https"} or not p.netloc:
            return "open_url needs an http(s) URL"
    return None


def act(action: dict[str, Any], approval_id: int = 0, task_id: int | None = None, scale: float = 1.0,
        type_writer=None) -> dict[str, Any]:
    """Run ONE action. Coordinates are in screenshot space; `scale` converts them to the real screen.

    Returns {"ok": bool, "message": str, "approval_id": int|None}.
    """
    err = validate(action)
    if err:
        return {"ok": False, "message": "INVALID: " + err}
    a = action["action"]
    if a in {"done", "fail"}:
        return {"ok": True, "message": a}
    if a == "wait":
        time.sleep(max(0.2, min(float(action.get("seconds", 1)), 10)))
        return {"ok": True, "message": "waited"}

    if a in {"click", "double_click", "right_click"}:
        size = screen_size()
        x = max(0, min(size["width"] - 1, round(int(action["x"]) * scale)))
        y = max(0, min(size["height"] - 1, round(int(action["y"]) * scale)))
        tool, args = "click", {"x": x, "y": y, "kind": a}
    elif a == "type":
        tool, args = "type_text", {"text": action["text"]}
    elif a == "key":
        tool, args = "press_key", {"key": action["key"].lower().strip()}
    elif a == "scroll":
        tool, args = "scroll", {"direction": action["direction"], "amount": max(1, min(int(action.get("amount", 3)), 10))}
    else:  # open_url
        tool, args = "open_browser", {"url": action["url"]}

    blocked = gate(tool, args, approval_id, task_id)
    if blocked:
        aid = None
        if "Approval #" in blocked:
            try:
                aid = int(blocked.split("Approval #")[1].split()[0])
            except Exception:
                pass
        return {"ok": False, "message": blocked, "approval_id": aid}

    gui = None if tool == "open_browser" else _gui()
    if tool == "click":
        {"click": gui.click, "double_click": gui.doubleClick, "right_click": gui.rightClick}[a](args["x"], args["y"])
        msg = f"{a} at ({args['x']}, {args['y']})"
    elif tool == "type_text":
        if type_writer is None:
            gui.write(args["text"], interval=0.015)
        else:
            gui.failSafeCheck()
            type_writer(args["text"])
        msg = "typed text"
    elif tool == "press_key":
        k = args["key"]
        gui.hotkey(*k.split("+")) if "+" in k else gui.press(k)
        msg = f"pressed {k}"
    elif tool == "scroll":
        gui.scroll(args["amount"] if args["direction"] == "up" else -args["amount"])
        msg = f"scrolled {args['direction']}"
    else:
        webbrowser.open(args["url"])
        msg = f"opened {args['url']}"
    return {"ok": True, "message": msg}
