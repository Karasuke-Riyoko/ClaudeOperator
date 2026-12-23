"""Model router: try the free local model first, escalate only if the output fails a check."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Callable

from workforce.usage import check_budget, record_usage

OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
Caller = Callable[[str, str], tuple[str, int, int]]  # (prompt, model) -> (text, tokens_in, tokens_out)


def call_ollama(prompt: str, model: str) -> tuple[str, int, int]:
    body = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode()
    req = urllib.request.Request(f"{OLLAMA_URL}/api/generate", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode())
    return data.get("response", ""), int(data.get("prompt_eval_count", 0)), int(data.get("eval_count", 0))


def call_gemini(prompt: str, model: str) -> tuple[str, int, int]:
    from google import genai

    key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("No GEMINI_API_KEY set.")
    r = genai.Client(api_key=key).models.generate_content(model=model, contents=prompt)
    u = getattr(r, "usage_metadata", None)
    return (r.text or ""), int(getattr(u, "prompt_token_count", 0) or 0), int(getattr(u, "candidates_token_count", 0) or 0)


# Local model per task type (all fit in an 8 GB GPU one at a time). Override any with
# WORKFORCE_MODEL_<TYPE>, e.g. WORKFORCE_MODEL_CODE_REVIEW, or everything with WORKFORCE_OLLAMA_MODEL.
LOCAL_MODELS = {
    # Names match the models installed in C:\Users\Asus\ai work\models (see MODELS_GUIDE.md there).
    "code_review": "coding-7b-qwen2.5-coder",
    "research": "general-7b-qwen2.5",
    "general": "general-7b-qwen2.5",
    "monitor": "fast-3b-llama3.2",
    "reasoning": "reasoning-8b-deepseek-r1-abliterated",
    "writing": "writing-8b-neuraldaredevil-abliterated",
    "vision": "vision-4b-qwen3.5-abliterated",
}
DEFAULT_LOCAL_MODEL = "general-7b-qwen2.5"


def local_model_for(task_type: str | None) -> str:
    t = (task_type or "general").lower()
    return (os.environ.get(f"WORKFORCE_MODEL_{t.upper()}")
            or os.environ.get("WORKFORCE_OLLAMA_MODEL")
            or LOCAL_MODELS.get(t, DEFAULT_LOCAL_MODEL))


def default_tiers(task_type: str | None = None) -> list[dict[str, Any]]:
    from workforce.index import DEFAULT_FLASH_MODEL

    return [
        {"provider": "ollama", "model": local_model_for(task_type), "call": call_ollama},
        {"provider": "gemini", "model": os.environ.get("WORKFORCE_GEMINI_MODEL", DEFAULT_FLASH_MODEL), "call": call_gemini},
    ]


def route(prompt: str, check: Callable[[str], bool] | None = None, tiers: list[dict[str, Any]] | None = None,
          task_id: int | None = None, db_path: str | Path | None = None, task_type: str | None = None) -> dict[str, Any]:
    """Run prompt through each tier in order; return the first answer that passes `check`.

    Every call is logged. Cloud tiers are skipped (not failed) once the daily cap is hit.
    """
    ok = check or (lambda t: bool(t.strip()))
    errors: list[str] = []
    for tier in tiers or default_tiers(task_type):
        try:
            check_budget(tier["provider"], db_path)
            text, tin, tout = tier["call"](prompt, tier["model"])
        except Exception as exc:  # tier unavailable (Ollama off, no key, over budget) -> try the next one
            errors.append(f"{tier['provider']}: {exc}")
            continue
        record_usage(tier["provider"], tier["model"], tin, tout, task_id=task_id, db_path=db_path)
        if ok(text):
            return {"text": text, "provider": tier["provider"], "model": tier["model"], "tokens": tin + tout, "tried": len(errors) + 1}
        errors.append(f"{tier['provider']}: failed check")
    raise RuntimeError("All model tiers failed: " + "; ".join(errors))
