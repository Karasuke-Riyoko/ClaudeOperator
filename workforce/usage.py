"""Token usage log and daily budget cap (cheap to call, no external deps)."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from workforce.db import connect, utc_now_iso

_DDL = """
CREATE TABLE IF NOT EXISTS usage_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_log(created_at);
"""

DEFAULT_DAILY_CAP = 200_000  # cloud tokens/day; local (Ollama) tokens are free and not capped


class BudgetExceeded(RuntimeError):
    """Raised when today's cloud token budget is used up."""


def daily_cap() -> int:
    try:
        return int(os.environ.get("WORKFORCE_DAILY_TOKEN_CAP", DEFAULT_DAILY_CAP))
    except ValueError:
        return DEFAULT_DAILY_CAP


def record_usage(provider: str, model: str, tokens_in: int, tokens_out: int,
                 task_id: int | None = None, db_path: str | Path | None = None) -> None:
    with connect(db_path) as conn:
        conn.executescript(_DDL)
        conn.execute(
            "INSERT INTO usage_log (task_id, provider, model, tokens_in, tokens_out, created_at) VALUES (?,?,?,?,?,?)",
            (task_id, provider, model, int(tokens_in), int(tokens_out), utc_now_iso()),
        )
        conn.commit()


def usage_summary(db_path: str | Path | None = None) -> dict[str, Any]:
    today = datetime.now(timezone.utc).date().isoformat()
    with connect(db_path) as conn:
        conn.executescript(_DDL)
        rows = conn.execute(
            "SELECT provider, SUM(tokens_in) AS tin, SUM(tokens_out) AS tout, COUNT(*) AS calls "
            "FROM usage_log WHERE created_at >= ? GROUP BY provider", (today,),
        ).fetchall()
    by = {r["provider"]: {"tokens": int(r["tin"] or 0) + int(r["tout"] or 0), "calls": int(r["calls"])} for r in rows}
    cloud = sum(v["tokens"] for k, v in by.items() if k != "ollama")
    cap = daily_cap()
    return {"date_utc": today, "by_provider": by, "cloud_tokens_today": cloud,
            "daily_cap": cap, "remaining": max(0, cap - cloud)}


def check_budget(provider: str, db_path: str | Path | None = None) -> None:
    if provider == "ollama":
        return
    s = usage_summary(db_path)
    if s["cloud_tokens_today"] >= s["daily_cap"]:
        raise BudgetExceeded(f"Daily cloud token cap reached ({s['daily_cap']}). Raise WORKFORCE_DAILY_TOKEN_CAP or wait until tomorrow (UTC).")
