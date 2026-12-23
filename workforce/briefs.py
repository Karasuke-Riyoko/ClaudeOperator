"""Short task briefs: one goal, a few small excerpts, strict output. Keeps prompts (and tokens) tiny.

Every task is a single fresh model call - no shared chat history is ever sent.
Payload fields understood by the prompt handlers:
  goal         - the one thing to do (falls back to prompt/description)
  doc_query    - search the local index (FTS5) and attach only short excerpts
  max_docs     - how many excerpts (default 3), max_chars - size of each (default 800)
  json_keys    - list of keys; the model must answer ONLY as JSON with exactly these keys
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable


def _excerpts(query: str, max_docs: int, max_chars: int, db_path: str | Path | None) -> list[str]:
    from workforce.index import get_document_excerpt, search_documents

    out: list[str] = []
    for hit in search_documents(query, db_path=db_path, limit=max_docs):
        doc = get_document_excerpt(hit["id"], db_path=db_path, query=query, max_chars=max_chars)
        out.append(f"[{doc.get('file_name') or hit.get('file_name')}] {str(doc.get('excerpt') or doc.get('text') or '')[:max_chars]}")
    return out


def build_brief(payload: dict[str, Any], description: str = "", db_path: str | Path | None = None) -> tuple[str, Callable[[str], bool] | None]:
    """Return (prompt, check). check validates strict JSON output when json_keys is given."""
    goal = str(payload.get("goal") or payload.get("prompt") or description or "").strip()
    if not goal:
        raise ValueError("Task needs payload.goal / payload.prompt / a description.")
    parts = [f"Goal: {goal}"]
    if payload.get("doc_query"):
        ex = _excerpts(str(payload["doc_query"]), int(payload.get("max_docs", 3)), int(payload.get("max_chars", 800)), db_path)
        if ex:
            parts.append("Context (excerpts only):\n" + "\n".join(ex))
    keys = payload.get("json_keys")
    check = None
    if keys:
        keys = [str(k) for k in keys]
        parts.append("Answer ONLY with a JSON object having exactly these keys: " + ", ".join(keys) + ". No other text.")

        def check(text: str) -> bool:  # noqa: F811
            t = text.strip()
            if t.startswith("```"):
                t = t.strip("`").removeprefix("json").strip()
            try:
                data = json.loads(t)
            except ValueError:
                return False
            return isinstance(data, dict) and set(data) == set(keys)
    else:
        parts.append("Be concise.")
    return "\n\n".join(parts), check
