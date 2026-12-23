"""Vision brain: screenshot + goal -> ONE next action as strict JSON.

Local Ollama vision by default, with an explicit opt-in for Gemini Flash vision.
Model output is parsed and validated; anything that isn't a valid action is rejected.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.request
from typing import Any

from workforce.hands import ACTIONS, ALLOWED_KEYS, validate
from workforce.router import OLLAMA_URL, local_model_for
from workforce.usage import check_budget, record_usage

SYSTEM = """You control a Windows PC to reach a GOAL. You see ONE screenshot ({w}x{h} px).
Reply with ONLY one JSON object, no other text. Choose exactly one:
{{"action":"click","x":INT,"y":INT,"why":"..."}}           (also "double_click", "right_click")
{{"action":"type","text":"...","why":"..."}}                (types into the focused field)
{{"action":"key","key":"enter","why":"..."}}                 allowed keys: {keys}
{{"action":"scroll","direction":"down","amount":3,"why":"..."}}
{{"action":"open_url","url":"https://...","why":"..."}}
{{"action":"wait","seconds":2,"why":"..."}}
{{"action":"done","why":"what was achieved"}}
{{"action":"fail","why":"why it cannot be done"}}
Rules: x,y are pixel coordinates in THIS screenshot. Type directly when the intended field
already has keyboard focus. Click the intended field first only if it needs focus.
Never enter passwords, payment details or personal data; reply "fail" instead.
If the goal is already reached, reply "done"."""


def build_prompt(goal: str, history: list[str], w: int, h: int) -> str:
    past = "\n".join(f"- {s}" for s in history[-6:]) or "- (none yet)"
    return (SYSTEM.format(w=w, h=h, keys=", ".join(sorted(ALLOWED_KEYS)))
            + f"\n\nGOAL: {goal}\nACTIONS SO FAR (latest last):\n{past}\n\nNext action JSON:")


def parse_action(text: str) -> dict[str, Any] | None:
    """Pull the first JSON object out of a model reply and validate it."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    for m in re.finditer(r"\{.*?\}", text, flags=re.S):
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("action") in ACTIONS and validate(obj) is None:
            return obj
    return None


def _ollama_vision(prompt: str, png: bytes, model: str) -> tuple[str, int, int]:
    body = json.dumps({
        "model": model, "stream": False, "format": "json",
        "options": {"temperature": 0.1},
        "messages": [{"role": "user", "content": prompt, "images": [base64.b64encode(png).decode()]}],
    }).encode()
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.loads(r.read().decode())
    return d.get("message", {}).get("content", ""), int(d.get("prompt_eval_count", 0)), int(d.get("eval_count", 0))


def _gemini_vision(prompt: str, png: bytes, model: str) -> tuple[str, int, int]:
    from google import genai
    from google.genai import types

    key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("No GEMINI_API_KEY set.")
    r = genai.Client(api_key=key).models.generate_content(
        model=model, contents=[types.Part.from_bytes(data=png, mime_type="image/png"), prompt])
    u = getattr(r, "usage_metadata", None)
    return (r.text or ""), int(getattr(u, "prompt_token_count", 0) or 0), int(getattr(u, "candidates_token_count", 0) or 0)


def tiers() -> list[dict[str, Any]]:
    models = [
        {"provider": "ollama", "model": os.environ.get("WORKFORCE_VISION_MODEL") or local_model_for("vision"), "call": _ollama_vision},
    ]
    if os.environ.get("WORKFORCE_ALLOW_CLOUD_VISION") == "1":
        models.append(
            {"provider": "gemini", "model": os.environ.get("WORKFORCE_GEMINI_VISION_MODEL", "gemini-2.5-flash"), "call": _gemini_vision}
        )
    return models


def next_action(goal: str, png: bytes, size: tuple[int, int], history: list[str], task_id: int | None = None,
                skip_local: bool = False, local_only: bool = False) -> dict[str, Any]:
    """Ask the vision tiers for one action. Returns the action plus which provider/model answered."""
    prompt = build_prompt(goal, history, *size)
    errors: list[str] = []
    models = tiers()
    if local_only:
        models = [tier for tier in models if tier["provider"] == "ollama"]
    for tier in models:
        if skip_local and len(models) > 1 and tier["provider"] == "ollama":
            continue
        for attempt in range(2):  # one re-ask per tier if the JSON is bad
            try:
                check_budget(tier["provider"])
                text, tin, tout = tier["call"](prompt if attempt == 0 else prompt + "\nONLY the JSON object!", png, tier["model"])
            except Exception as exc:
                errors.append(f"{tier['provider']}: {exc}")
                break
            record_usage(tier["provider"], tier["model"], tin, tout, task_id=task_id)
            action = parse_action(text)
            if action:
                return {**action, "_provider": tier["provider"], "_model": tier["model"]}
            errors.append(f"{tier['provider']}: invalid JSON: {text[:120]!r}")
    raise RuntimeError("No vision model gave a valid action: " + "; ".join(errors))
