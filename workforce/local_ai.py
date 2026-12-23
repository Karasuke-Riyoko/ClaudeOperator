"""Bridge to the local AI suite in C:\\Users\\Asus\\ai work (Ollama models, voice studio, image/video studio)."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Any

AI_WORK = Path(os.environ.get("AI_WORK_DIR", r"C:\Users\Asus\ai work"))
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
SERVICES = {
    "ollama": OLLAMA_URL + "/api/tags",
    "voice_studio": "http://127.0.0.1:7860/",
    "media_studio": "http://127.0.0.1:7861/",
    "comfyui": "http://127.0.0.1:8188/system_stats",
}


def _up(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=0.5):
            return True
    except Exception:
        return False


def status() -> dict[str, Any]:
    """Which local AI services are running, and which Ollama models are installed."""
    out: dict[str, Any] = {name: _up(url) for name, url in SERVICES.items()}
    out["ai_work_dir_exists"] = AI_WORK.exists()
    out["models"] = []
    if out["ollama"]:
        try:
            with urllib.request.urlopen(SERVICES["ollama"], timeout=2) as r:
                out["models"] = sorted(m["name"] for m in json.loads(r.read().decode()).get("models", []))
        except Exception:
            pass
    return out


def missing_models(wanted: dict[str, str]) -> list[str]:
    """Router model names that Ollama doesn't have (names are matched with or without ':latest')."""
    have = {m.removesuffix(":latest") for m in status()["models"]}
    return sorted({m for m in wanted.values() if m.removesuffix(":latest") not in have})


def generate_image(prompt: str, negative: str = "blurry, low quality", **opts: Any) -> dict[str, Any]:
    """Queue a text-to-image job on the Media Studio (START_IMAGE_VIDEO.bat must be running)."""
    return _post("http://127.0.0.1:7861/api/image", {"prompt": prompt, "negative": negative, **opts})


def generate_video(prompt: str, negative: str = "blurry, static", **opts: Any) -> dict[str, Any]:
    return _post("http://127.0.0.1:7861/api/video", {"prompt": prompt, "negative": negative, **opts})


def speak(text: str, voice: str = "af_sarah", lang: str = "en-us", speed: float = 1.0) -> bytes:
    """Return WAV bytes from the Kokoro Voice Studio (START_VOICE.bat must be running)."""
    body = json.dumps({"text": text, "voice": voice, "lang": lang, "speed": speed}).encode()
    req = urllib.request.Request("http://127.0.0.1:7860/api/tts", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def _post(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())
