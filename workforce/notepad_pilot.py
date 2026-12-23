"""Supervised, local-only write to a fresh Notepad document."""
import ctypes
import subprocess
import tempfile
import time
from pathlib import Path

from workforce import DEFAULT_DATA_DIR, safety
from workforce.computer_agent import _empty_notepad_target, _foreground_window, run_goal


def run_pilot(task_id, deadline):
    import win32api
    import win32gui
    def active():
        if safety.is_stopped() or time.monotonic() >= deadline:
            raise RuntimeError("Notepad pilot stopped or timed out")

    active()
    scratch = DEFAULT_DATA_DIR / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"pilot-{task_id}-", dir=scratch))
    document = folder / (folder.name + ".txt")
    document.touch(exist_ok=False)
    subprocess.Popen(["notepad.exe", str(document)])
    until = min(deadline, time.monotonic() + 30)
    activated = False
    while time.monotonic() < until:
        active()
        target = _empty_notepad_target(_foreground_window())
        if target and document.stem in target[3]:
            break
        if not activated:
            windows = []
            win32gui.EnumWindows(lambda hwnd, _: windows.append(hwnd), None)
            matches = [hwnd for hwnd in windows if win32gui.GetClassName(hwnd) == "Notepad"
                       and document.stem in win32gui.GetWindowText(hwnd)]
            if len(matches) == 1:
                win32api.keybd_event(18, 0, 0, 0)
                win32api.keybd_event(18, 0, 2, 0)
                win32gui.SetForegroundWindow(matches[0])
                activated = True
        time.sleep(.1)
    else:
        raise RuntimeError("Could not identify the focused scratch Notepad editor")

    def editor_text():
        buffer = ctypes.create_unicode_buffer(16)
        ctypes.windll.user32.SendMessageW(ctypes.c_void_p(target[2]), 13, len(buffer), ctypes.byref(buffer))
        return buffer.value

    confirmation = safety.pilot_confirmation.set(True)
    try:
        run = run_goal("The empty Notepad editor has focus. Type exactly hi once using the type action.",
                       task_id=task_id, deadline=deadline, verify_goal=lambda: editor_text() == "hi",
                       notepad_target=target)
    finally:
        safety.pilot_confirmation.reset(confirmation)
    if run["status"] != "completed":
        raise RuntimeError(f"{run['run_id']}: {run['result']}")
    active()
    content = editor_text()
    if content != "hi":
        raise RuntimeError("Notepad contents changed before saving")
    saved = folder / "verified.txt"
    with saved.open("x", encoding="utf-8") as output:
        output.write(content)
    readback = saved.read_text(encoding="utf-8")
    if readback != content:
        raise RuntimeError("Scratch file readback failed")
    return {"run_id": run["run_id"], "scratch_file": str(saved), "readback": readback}
