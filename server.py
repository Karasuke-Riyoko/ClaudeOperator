from __future__ import annotations

import io
import time
from pathlib import Path
from urllib.parse import urlparse
import webbrowser

import mss
import pyautogui
from PIL import Image as PILImage
from mcp.server.fastmcp import FastMCP, Image as MCPImage

from workforce.safety import gate, is_stopped

ROOT = Path.home() / "ClaudeOperator"
SCREENSHOTS = ROOT / "screenshots"
WORKSPACE = ROOT / "workspace"
SCREENSHOTS.mkdir(parents=True, exist_ok=True)
WORKSPACE.mkdir(parents=True, exist_ok=True)

# Emergency stop: move mouse to the upper-left corner.
pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.25

mcp = FastMCP("Windows Operator")


def safe_workspace_path(relative_path: str) -> Path:
    """Resolve a path strictly inside ~/ClaudeOperator/workspace."""
    candidate = (WORKSPACE / relative_path).resolve()
    if candidate != WORKSPACE.resolve() and WORKSPACE.resolve() not in candidate.parents:
        raise ValueError("Path must stay inside the ClaudeOperator workspace.")
    return candidate


@mcp.tool()
def screen_info() -> dict:
    """Return the primary monitor dimensions."""
    with mss.mss() as sct:
        monitor = sct.monitors[1]
        return {"width": monitor["width"], "height": monitor["height"]}


@mcp.tool()
def screenshot() -> MCPImage:
    """Capture the primary monitor and return the screenshot as an image."""
    if is_stopped():
        raise RuntimeError("Kill switch is ON. Ask the user to press Resume in the dashboard.")
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[1])
        rgb = PILImage.frombytes("RGB", shot.size, shot.rgb)
        output = io.BytesIO()
        rgb.save(output, format="PNG")
        path = SCREENSHOTS / f"screen_{int(time.time())}.png"
        rgb.save(path)
        return MCPImage(data=output.getvalue(), format="png")


@mcp.tool()
def click(x: int, y: int, approval_id: int = 0) -> str:
    """Click a coordinate on the primary monitor."""
    blocked = gate("click", {"x": x, "y": y}, approval_id)
    if blocked:
        return blocked
    with mss.mss() as sct:
        monitor = sct.monitors[1]
        if not (0 <= x < monitor["width"] and 0 <= y < monitor["height"]):
            return "Coordinate is outside the primary monitor."
    pyautogui.click(x, y)
    return f"Clicked at ({x}, {y})."


@mcp.tool()
def type_text(text: str, approval_id: int = 0) -> str:
    """Type plain text into the currently focused app (maximum 500 characters). Risky text needs approval."""
    blocked = gate("type_text", {"text": text}, approval_id)
    if blocked:
        return blocked
    if len(text) > 500:
        return "Text is too long; limit is 500 characters."
    pyautogui.write(text, interval=0.015)
    return "Text typed. Note: PyAutoGUI typing is best for basic Latin characters."


@mcp.tool()
def press_key(key: str, approval_id: int = 0) -> str:
    """Press an approved key or shortcut. delete/win/ctrl+x need approval."""
    allowed = {
        "enter", "esc", "tab", "space", "backspace", "delete",
        "up", "down", "left", "right", "home", "end",
        "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+a", "ctrl+s",
        "ctrl+z", "ctrl+shift+s", "alt+tab", "win"
    }
    normalized = key.lower().strip()
    if normalized not in allowed:
        return f"Shortcut not allowed. Choose one of: {', '.join(sorted(allowed))}"
    blocked = gate("press_key", {"key": normalized}, approval_id)
    if blocked:
        return blocked
    if "+" in normalized:
        pyautogui.hotkey(*normalized.split("+"))
    else:
        pyautogui.press(normalized)
    return f"Pressed {normalized}."


@mcp.tool()
def scroll(direction: str, amount: int = 3, approval_id: int = 0) -> str:
    """Scroll up or down by 1–10 wheel units."""
    if direction not in {"up", "down"} or not 1 <= amount <= 10:
        return "Use direction='up' or 'down' and amount from 1 to 10."
    blocked = gate("scroll", {"direction": direction, "amount": amount}, approval_id)
    if blocked:
        return blocked
    pyautogui.scroll(amount if direction == "up" else -amount)
    return "Scroll completed."


@mcp.tool()
def open_browser(url: str, approval_id: int = 0) -> str:
    """Open an HTTP(S) URL in the default browser. Banking/payment/login-looking URLs need approval."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return "Only valid HTTP or HTTPS URLs are allowed."
    blocked = gate("open_browser", {"url": url}, approval_id)
    if blocked:
        return blocked
    webbrowser.open(url)
    return f"Opened {url}."


@mcp.tool()
def list_workspace_files(relative_folder: str = ".") -> list[str]:
    """List files under the dedicated workspace folder only."""
    folder = safe_workspace_path(relative_folder)
    if not folder.exists() or not folder.is_dir():
        return ["Folder does not exist."]
    return [str(p.relative_to(WORKSPACE)) for p in folder.iterdir()]


@mcp.tool()
def read_workspace_file(relative_path: str) -> str:
    """Read a UTF-8 text file inside the dedicated workspace only."""
    path = safe_workspace_path(relative_path)
    if not path.is_file():
        return "File not found."
    if path.stat().st_size > 1_000_000:
        return "File exceeds the 1 MB safety limit."
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "This starter tool reads UTF-8 text files only."


@mcp.tool()
def write_workspace_file(relative_path: str, content: str) -> str:
    """Create or overwrite a UTF-8 text file inside workspace. Ask user before overwriting."""
    path = safe_workspace_path(relative_path)
    if len(content) > 100_000:
        return "Content exceeds the 100 KB safety limit."
    if path.exists():
        return "File already exists. Ask the user before overwriting it."
    blocked = gate("write_workspace_file", {"path": str(relative_path), "chars": len(content)})
    if blocked:
        return blocked
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return f"Created {path.relative_to(WORKSPACE)}."


if __name__ == "__main__":
    mcp.run(transport="stdio")
