"""Opt-in Windows integration check. Run from ClaudeOperator with python -m tests.live_notepad."""
import ctypes
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import win32gui

from workforce import safety
from workforce.dashboard import create_app_server
from workforce.hands import act


def editor_for(title):
    windows = []
    win32gui.EnumWindows(lambda hwnd, _: windows.append(hwnd), None)
    for window in windows:
        if title not in win32gui.GetWindowText(window) or win32gui.GetClassName(window) != "Notepad":
            continue
        controls = []
        win32gui.EnumChildWindows(window, lambda hwnd, _: controls.append(hwnd), None)
        editors = [h for h in controls if win32gui.IsWindowVisible(h)
                   and win32gui.GetClassName(h).lower() in {"edit", "richeditd2dpt", "richedit50w"}]
        if len(editors) == 1:
            return window, editors[0]
    return None


def read_text(editor):
    buf = ctypes.create_unicode_buffer(1024)
    ctypes.windll.user32.SendMessageW(ctypes.c_void_p(editor), 13, len(buf), ctypes.byref(buf))
    return buf.value


def run():
    if safety.is_stopped():
        raise RuntimeError("Global STOP is active")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        doc = root / (root.name + "-pilot.txt")
        doc.touch()
        os.environ.update(WORKFORCE_DB_PATH=str(root / "pilot.db"), WORKFORCE_CONFIRM="all",
                          WORKFORCE_STOP_FILE=str(root / "STOP"))
        server = create_app_server(port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with urllib.request.urlopen(base) as response:
                token = re.search(rb'name="wf-token" content="([^"]+)"', response.read())[1].decode()

            def post(route, body):
                req = urllib.request.Request(base + route, data=json.dumps(body).encode(),
                    headers={"Content-Type": "application/json", "X-Workforce-Token": token})
                with urllib.request.urlopen(req, timeout=5) as response:
                    return json.load(response)

            subprocess.Popen(["notepad.exe", str(doc)])
            deadline = time.monotonic() + 15
            while not (target := editor_for(doc.stem)) and time.monotonic() < deadline:
                time.sleep(.2)
            if not target:
                raise RuntimeError("Scratch Notepad window and editor unavailable")
            window, editor = target
            def type_hi(approval=0):
                if editor_for(doc.stem) != target or win32gui.GetForegroundWindow() != window:
                    raise RuntimeError("Scratch window lost focus")
                return act({"action": "type", "text": "hi"}, approval_id=approval)

            assert read_text(editor) == ""
            pending = type_hi()
            assert not pending["ok"] and pending["approval_id"] and read_text(editor) == ""
            post("/api/safety/decide", {"id": pending["approval_id"], "approve": False})
            rejected = type_hi(pending["approval_id"])
            assert not rejected["ok"] and read_text(editor) == ""
            aid = rejected["approval_id"]
            post("/api/safety/decide", {"id": aid, "approve": True})
            assert type_hi(aid)["ok"]
            assert read_text(editor) == "hi"
            pending = type_hi()
            post("/api/safety/decide", {"id": pending["approval_id"], "approve": True})
            post("/api/safety/stop", {"on": True})
            blocked = type_hi(pending["approval_id"])
            assert not blocked["ok"] and "kill switch" in blocked["message"]
            assert read_text(editor) == "hi"
            print("PASS: pending and denial held editor empty; approved readback='hi'; STOP blocked approved input; final readback='hi'.")
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    run()
