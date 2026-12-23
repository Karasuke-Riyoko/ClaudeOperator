"""Interactive local-only pilot. Requires Playwright and installed Microsoft Edge."""
import os
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import win32api
import win32gui
from playwright.sync_api import sync_playwright

from tests.live_notepad import editor_for, read_text
from workforce import safety, computer_agent
from workforce.dashboard import create_app_server


def run():
    if safety.is_stopped():
        raise RuntimeError("Operator STOP is active")
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as playwright:
        root = Path(folder)
        os.environ.update(WORKFORCE_CONFIRM="all", WORKFORCE_ALLOW_CLOUD_VISION="0",
                          WORKFORCE_DB_PATH=str(root / "test.db"), WORKFORCE_STOP_FILE=str(root / "STOP"))
        server = create_app_server(port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        browser = playwright.chromium.launch(channel="msedge", headless=False)
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}")
            page.locator('[data-tab="safety"]').click()
            page.evaluate("(title) => document.title = title", root.name + "-control")
            doc = root / (root.name + "-vision.txt")
            doc.touch()
            subprocess.Popen(["notepad.exe", str(doc)])
            deadline = time.monotonic() + 20
            while not (target := editor_for(doc.stem)) and time.monotonic() < deadline:
                time.sleep(.1)
            assert target, "scratch Notepad unavailable"
            window, editor = target
            def focus(hwnd=window):
                win32api.keybd_event(18, 0, 0, 0)
                win32api.keybd_event(18, 0, 2, 0)
                win32gui.SetForegroundWindow(hwnd)
                limit = time.monotonic() + 3
                while win32gui.GetForegroundWindow() != hwnd and time.monotonic() < limit:
                    time.sleep(.05)
                assert win32gui.GetForegroundWindow() == hwnd

            for stop in (False, True):
                focus()
                expected = "." if stop else "hi"
                goal = f"The Notepad editor already has keyboard focus. Type exactly {expected!r} once at the caret using the type action. Then report done. No clicks or shortcuts."
                def verified():
                    return editor_for(doc.stem) == target and read_text(editor) == ("hi." if stop else "hi")
                future = pool.submit(computer_agent.run_goal, goal, 3, deadline=time.monotonic()+240,
                                     verify_goal=verified)
                deadline = time.monotonic() + 230
                while not future.done() and time.monotonic() < deadline:
                    requests = safety.pending_approvals()
                    if requests:
                        break
                    time.sleep(.2)
                if future.done():
                    raise RuntimeError(future.result().get("result"))
                request, = requests
                print("Pending", request["detail"], flush=True)
                assert request["tool"] == "type_text"
                import json
                assert json.loads(request["detail"].split(" ", 1)[1]) == {"text": expected}
                page.bring_to_front()
                windows = []
                win32gui.EnumWindows(lambda h, _: windows.append(h), None)
                control, = [h for h in windows if root.name + "-control" in win32gui.GetWindowText(h)]
                focus(control)
                assert read_text(editor) == ("hi" if stop else "")
                if stop:
                    page.locator("#stop-btn").click()
                else:
                    page.get_by_role("button", name="Approve", exact=True).click()
                    time.sleep(2.5)
                    assert win32gui.GetForegroundWindow() == control
                    assert read_text(editor) == ""
                    focus()
                result = future.result(timeout=245)
                print(result["run_id"], result["status"], result["result"], repr(read_text(editor)), flush=True)
                assert read_text(editor) == "hi"
                assert result["status"] == ("stopped" if stop else "completed")
                if stop:
                    assert safety.is_stopped()
        finally:
            safety.set_stopped(True)
            pool.shutdown(wait=True)
            browser.close()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    run()
