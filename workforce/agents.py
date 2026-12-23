"""Read-only local AI agent discovery for the Windows host."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class AgentSpec:
    """Declarative specification for detecting an agent installed on Windows."""

    agent_id: str
    name: str
    kind: str
    role: str
    cli_commands: tuple[str, ...] = ()
    exe_paths: tuple[str, ...] = ()
    config_dirs: tuple[str, ...] = ()
    package_prefixes: tuple[str, ...] = ()
    extension_prefixes: tuple[str, ...] = ()
    version_args: tuple[str, ...] = ()


def _home() -> Path:
    return Path.home()


def _local_app_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(_home() / "AppData" / "Local")))


AGENT_SPECS: tuple[AgentSpec, ...] = (
    AgentSpec(
        agent_id="antigravity",
        name="Antigravity",
        kind="orchestrator",
        role="Central Windows AI orchestrator & agent platform",
        cli_commands=("agy", "antigravity"),
        exe_paths=(
            r"AppData\Local\Programs\antigravity\Antigravity.exe",
            r"AppData\Local\Programs\Antigravity IDE\Antigravity IDE.exe",
        ),
        config_dirs=(r".gemini", r".antigravity-ide"),
    ),
    AgentSpec(
        agent_id="claude-code",
        name="Claude Code",
        kind="cli_agent",
        role="Complex reasoning, coding & code review CLI",
        cli_commands=("claude",),
        exe_paths=(r".local\bin\claude.exe",),
        config_dirs=(r".claude",),
        extension_prefixes=("anthropic.claude-code-",),
        version_args=("--version",),
    ),
    AgentSpec(
        agent_id="claude-desktop",
        name="Claude Desktop",
        kind="desktop_app",
        role="Desktop assistant & MCP host",
        config_dirs=(r".claude",),
        package_prefixes=("AnthropicPBC.Claude_", "Claude_"),
    ),
    AgentSpec(
        agent_id="codex",
        name="OpenAI Codex",
        kind="desktop_app",
        role="Coding & autonomous computer-use agent",
        cli_commands=("codex",),
        config_dirs=(r".codex",),
        package_prefixes=("OpenAI.Codex_",),
    ),
    AgentSpec(
        agent_id="kimi",
        name="Kimi",
        kind="desktop_app",
        role="Desktop AI assistant",
        exe_paths=(r"AppData\Local\Programs\Kimi\Kimi.exe",),
    ),
    AgentSpec(
        agent_id="cursor",
        name="Cursor",
        kind="ide_agent",
        role="AI code editor",
        cli_commands=("cursor",),
        exe_paths=(r"AppData\Local\Programs\cursor\Cursor.exe",),
        config_dirs=(r".cursor",),
    ),
    AgentSpec(
        agent_id="ollama",
        name="Ollama",
        kind="local_llm",
        role="Local open-weight model runtime",
        cli_commands=("ollama",),
        exe_paths=(r"AppData\Local\Programs\Ollama\ollama.exe",),
        config_dirs=(r".ollama",),
        version_args=("--version",),
    ),
    AgentSpec(
        agent_id="copilot",
        name="GitHub Copilot",
        kind="ide_agent",
        role="IDE coding assistant",
        cli_commands=("copilot",),
        config_dirs=(r".copilot",),
        extension_prefixes=("github.copilot",),
    ),
    AgentSpec(
        agent_id="perplexity",
        name="Perplexity",
        kind="desktop_app",
        role="Web research assistant",
        config_dirs=(r".perplexity",),
        package_prefixes=("PerplexityAI.PerplexityApp_",),
    ),
    AgentSpec(
        agent_id="replit",
        name="Replit Desktop",
        kind="desktop_app",
        role="Cloud/desktop development environment",
        exe_paths=(r"AppData\Local\Programs\@replitdesktop\Replit.exe",),
    ),
)

def _cli(agent_id, name, role, cmds, cfg=(), exts=(), kind="cli_agent", exes=(), pkgs=(), ver=("--version",)):
    return AgentSpec(agent_id=agent_id, name=name, kind=kind, role=role, cli_commands=tuple(cmds),
                     exe_paths=tuple(exes), config_dirs=tuple(cfg), package_prefixes=tuple(pkgs),
                     extension_prefixes=tuple(exts), version_args=tuple(ver) if cmds else ())


# Free / open-source agents (detected only; nothing is installed or run beyond --version).
EXTRA_AGENT_SPECS: tuple[AgentSpec, ...] = (
    _cli("opencode", "OpenCode", "Open-source terminal coding agent (any model, incl. Ollama)", ("opencode",), (r".config\opencode", r".opencode")),
    _cli("goose", "Goose", "Open-source agent with MCP extensions (Linux Foundation)", ("goose",), (r".config\goose",)),
    _cli("aider", "Aider", "Git-native AI pair programmer", ("aider",), (r".aider",)),
    _cli("hermes", "Hermes Agent", "Self-improving persistent-memory agent (Nous Research)", ("hermes",), (r".hermes",)),
    _cli("openclaw", "OpenClaw", "Always-on personal agent via WhatsApp/Telegram/Slack", ("openclaw",), (r".openclaw",)),
    _cli("paperclip", "Paperclip", "Orchestration layer: org charts, budgets, tickets for agents", ("paperclipai", "paperclip"), (r".paperclip",), ver=()),
    _cli("gemini-cli", "Gemini CLI", "Google terminal agent (free API key: Flash, ~250 req/day)", ("gemini",), (r".gemini",)),
    _cli("cline", "Cline", "Open-source VS Code coding agent", (), (), exts=("saoudrizwan.claude-dev-",), kind="ide_extension"),
    _cli("continue", "Continue", "Open-source IDE assistant", (), (r".continue",), exts=("continue.continue-",), kind="ide_extension"),
    _cli("lm-studio", "LM Studio", "Local model runner", (), (r".lmstudio", r".cache\lm-studio"), kind="desktop_app",
         exes=(r"AppData\Local\Programs\LM Studio\LM Studio.exe",)),
    _cli("jan", "Jan", "Offline local assistant", (), (r"jan",), kind="desktop_app",
         exes=(r"AppData\Local\Programs\jan\Jan.exe",)),
    _cli("windsurf", "Windsurf", "AI IDE", ("windsurf",), (r".windsurf", r".codeium"), kind="ide"),
    _cli("chatgpt", "ChatGPT Desktop", "OpenAI desktop assistant", (), (), kind="desktop_app", pkgs=("OpenAI.ChatGPT",)),
)

AGENT_SPECS = AGENT_SPECS + EXTRA_AGENT_SPECS


def _find_executable(spec: AgentSpec) -> str:
    home = _home()
    for rel in spec.exe_paths:
        candidate = home / rel
        if candidate.is_file():
            return str(candidate)
    for cmd in spec.cli_commands:
        found = shutil.which(cmd)
        if found:
            return found
    return ""


def _find_existing_paths(rel_dirs: tuple[str, ...]) -> list[str]:
    home = _home()
    found: list[str] = []
    for rel in rel_dirs:
        p = home / rel
        if p.exists():
            found.append(str(p))
    return found


def _find_store_packages(prefixes: tuple[str, ...]) -> list[str]:
    if not prefixes:
        return []
    packages_dir = _local_app_data() / "Packages"
    if not packages_dir.is_dir():
        return []
    matches: list[str] = []
    for entry in packages_dir.iterdir():
        if entry.is_dir() and any(entry.name.startswith(pref) for pref in prefixes):
            matches.append(entry.name)
    return sorted(matches)


def _find_ide_extensions(prefixes: tuple[str, ...]) -> list[str]:
    if not prefixes:
        return []
    home = _home()
    found: list[str] = []
    for root in (home / ".vscode" / "extensions", home / ".antigravity-ide" / "extensions"):
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if entry.is_dir() and any(entry.name.startswith(pref) for pref in prefixes):
                found.append(entry.name)
    return sorted(found)


def _probe_cli_version(executable: str, args: tuple[str, ...]) -> str:
    if not executable or not args:
        return ""
    try:
        completed = subprocess.run(
            [executable, *args],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
        raw = (completed.stdout or completed.stderr or "").strip()
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        return lines[-1] if lines else ""
    except Exception:
        return ""


def _probe_ollama_status() -> tuple[str, list[str]]:
    manifests_dir = _home() / ".ollama" / "models" / "manifests"
    local_models: list[str] = []
    if manifests_dir.is_dir():
        for item in manifests_dir.rglob("*"):
            if item.is_file():
                rel = item.relative_to(manifests_dir)
                local_models.append("/".join(rel.parts[-2:]))

    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=0.25) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            running_models = [m.get("name", "") for m in payload.get("models", []) if m.get("name")]
            return "running", running_models or local_models
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return "stopped", local_models


def discover_local_agents(include_versions: bool = True) -> list[dict[str, Any]]:
    """Discover AI agents installed on this Windows machine without reading credentials."""
    results: list[dict[str, Any]] = []
    for spec in AGENT_SPECS:
        exe = _find_executable(spec)
        configs = _find_existing_paths(spec.config_dirs)
        packages = _find_store_packages(spec.package_prefixes)
        extensions = _find_ide_extensions(spec.extension_prefixes)

        if not (exe or configs or packages or extensions):
            continue

        version = _probe_cli_version(exe, spec.version_args) if include_versions else ""
        details: list[str] = []
        status = "installed" if (exe or packages or extensions) else "configured"

        if spec.agent_id == "ollama" and exe:
            daemon_state, models = _probe_ollama_status()
            status = "running" if daemon_state == "running" else "stopped"
            match = re.search(r"\b(\d+\.\d+\.\d+)\b", version)
            if match:
                version = f"ollama {match.group(1)}"
            details.append(f"daemon {daemon_state}")
            if models:
                details.append(f"{len(models)} local model(s)")
        elif spec.agent_id == "copilot" and exe and "copilot-shim" in exe.lower():
            # VS Code ships a shim exe even before `copilot` CLI binary is installed.
            status = "configured" if not extensions else "installed"
            details.append("VS Code shim (CLI not installed)")

        if version:
            details.append(version)
        elif packages:
            details.append(packages[0])
        elif extensions:
            details.append(extensions[0])
        elif exe and not details:
            details.append(Path(exe).name)

        results.append(
            {
                "id": spec.agent_id,
                "name": spec.name,
                "kind": spec.kind,
                "role": spec.role,
                "status": status,
                "executable": exe,
                "config_dirs": configs,
                "store_packages": packages,
                "ide_extensions": extensions,
                "version": version,
                "summary": " · ".join(details) if details else "detected",
            }
        )
    return results
