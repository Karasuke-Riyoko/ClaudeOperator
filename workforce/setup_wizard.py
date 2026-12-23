"""AI Workplace setup check: one report of what's ready, what's missing, and how to fix it.

Read-only: it never installs or downloads anything by itself. Writes data/setup_report.md.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import urllib.request
from datetime import datetime
from typing import Any

from workforce import DEFAULT_DATA_DIR, ROOT_DIR

NEEDED_PY = ["mcp", "pyautogui", "mss", "PIL", "google.genai"]


def _up(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3):
            return True
    except Exception:
        return False


def run_checks() -> dict[str, Any]:
    checks: list[dict[str, str]] = []

    def add(name: str, ok: bool, fix: str = "") -> None:
        checks.append({"name": name, "ok": "yes" if ok else "NO", "fix": "" if ok else fix})

    add("Running inside .venv", ".venv" in sys.executable,
        "Use .venv\\Scripts\\python.exe (or double-click Setup AI Workplace.bat)")
    for mod in NEEDED_PY:
        add(f"Python package: {mod}", importlib.util.find_spec(mod.split(".")[0]) is not None and
            (mod != "google.genai" or importlib.util.find_spec("google.genai") is not None),
            ".venv\\Scripts\\pip install -r requirements.txt")

    from workforce.router import OLLAMA_URL, LOCAL_MODELS
    ollama_ok = _up(f"{OLLAMA_URL}/api/tags")
    add("Ollama running", ollama_ok, "Start Ollama (install from ollama.com if missing)")
    have: set[str] = set()
    if ollama_ok:
        try:
            with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=3) as r:
                have = {m["name"].split(":")[0] for m in json.loads(r.read().decode()).get("models", [])}
        except Exception:
            pass
        for role, model in LOCAL_MODELS.items():
            add(f"Model for {role}: {model}", model.split(":")[0] in have,
                f"ollama pull / create {model}  (see ai work\\MODELS_GUIDE.md)")

    add("Gemini key (cloud fallback)", bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")),
        "Optional: set GEMINI_API_KEY for the free-tier fallback")

    try:
        from workforce.local_ai import AI_WORK, status as ai_status
        add("'ai work' folder found", AI_WORK.exists(), f"Expected at {AI_WORK}")
        st = ai_status()
        from workforce.local_ai import SERVICES
        for svc in SERVICES:
            if svc != "ollama":
                add(f"ai work service: {svc}", bool(st.get(svc)), "Optional: start it with its START_*.bat in 'ai work'")
    except Exception as exc:
        add("'ai work' bridge", False, f"local_ai status failed: {exc}")

    add("Dashboard reachable (:8765)", _up("http://127.0.0.1:8765/api/status"), "Run Start Workforce OS.bat")
    add("Eyes+Hands bridge (:8770)", _up("http://127.0.0.1:8770/openapi.json"), "Run Start Eyes and Hands Bridge.bat")
    add("Kill switch OFF", not (DEFAULT_DATA_DIR / "STOP").exists(), "Press Resume in the dashboard Safety tab")
    add("Node.js (for MCP clients)", shutil.which("node") is not None, "Optional: install Node.js LTS")

    ready = sum(c["ok"] == "yes" for c in checks)
    return {"when": datetime.now().isoformat(timespec="seconds"), "ready": ready, "total": len(checks), "checks": checks}


def write_report(result: dict[str, Any]) -> str:
    lines = [f"# AI Workplace setup report", f"{result['when']} - {result['ready']}/{result['total']} ready", "",
             "| Check | OK | How to fix |", "|---|---|---|"]
    lines += [f"| {c['name']} | {c['ok']} | {c['fix']} |" for c in result["checks"]]
    lines += ["", "Next: open ANY_AI_SETUP.md to plug any AI tool into your PC's eyes and hands."]
    path = DEFAULT_DATA_DIR / "setup_report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)


if __name__ == "__main__":
    r = run_checks()
    for c in r["checks"]:
        print(f"[{'OK' if c['ok']=='yes' else '!!'}] {c['name']}" + (f"  ->  {c['fix']}" if c["fix"] else ""))
    print(f"\n{r['ready']}/{r['total']} ready. Report: {write_report(r)}")
