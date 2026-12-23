"""Safety layer for PC control: kill switch, action log, approvals, rate limit.

Used by server.py (the PC-control MCP server) and by the dashboard.
- Kill switch: an empty file named STOP in the data folder blocks every action and stops the worker.
- Action log: every allowed/blocked action is recorded in the SQLite action_log table.
- Approvals: risky actions are blocked until you press Approve in the dashboard. An approval is
  for ONE exact action, works once, and expires after APPROVAL_TTL_S seconds.
- Rate limit: more than MAX_ACTIONS_PER_MIN allowed actions in a minute are blocked (runaway-loop guard).
- Strict mode: set WORKFORCE_CONFIRM=all to require approval for every click/type/key/open.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from workforce import DEFAULT_DATA_DIR
from workforce.db import connect, utc_now_iso

APPROVAL_TTL_S = 600
MAX_ACTIONS_PER_MIN = 60

RISKY_KEYS = {"delete", "win", "ctrl+x"}
RISKY_TEXT = re.compile(
    r"\b(delete|remove|erase|format|pay|payment|purchase|buy|checkout|send|submit|confirm|install|"
    r"uninstall|password|passwd|sudo|rm|del|shutdown|transfer|wire|login|sign in)\b", re.I)
RISKY_URL = re.compile(r"(bank|pay|checkout|wallet|billing|login|signin|account|crypto|exchange)", re.I)
GATED_TOOLS = {"click", "type_text", "press_key", "open_browser", "scroll"}


def stop_file() -> Path:
    override = os.environ.get("WORKFORCE_STOP_FILE", "").strip()
    return Path(override) if override else DEFAULT_DATA_DIR / "STOP"


def is_stopped() -> bool:
    return stop_file().exists()


def set_stopped(on: bool) -> bool:
    f = stop_file()
    if on:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("stopped from dashboard", encoding="utf-8")
    elif f.exists():
        f.unlink()
    return is_stopped()


def _fingerprint(tool: str, args: dict[str, Any]) -> str:
    return tool + ":" + json.dumps(args, sort_keys=True, default=str)


def _detail(tool: str, args: dict[str, Any]) -> str:
    return (tool + " " + json.dumps(args, default=str))[:300]


def log_action(tool: str, args: dict[str, Any], outcome: str, task_id: int | None = None,
               db_path: str | Path | None = None) -> None:
    with connect(db_path) as conn:
        conn.execute("INSERT INTO action_log (tool, detail, outcome, task_id, created_at) VALUES (?,?,?,?,?)",
                     (tool, _detail(tool, args), outcome, task_id, utc_now_iso()))
        conn.commit()


def recent_actions(limit: int = 50, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM action_log ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)).fetchall()
    return [dict(r) for r in rows]


from contextvars import ContextVar

pilot_confirmation = ContextVar("pilot_confirmation", default=False)


def risk_reason(tool: str, args: dict[str, Any]) -> str:
    """Return why an action needs approval, or '' if it can run freely."""
    if tool not in GATED_TOOLS:
        return ""
    if pilot_confirmation.get() or os.environ.get("WORKFORCE_CONFIRM", "").lower() == "all":
        return "strict mode: every input action needs approval"
    if tool == "press_key" and str(args.get("key", "")).lower().strip() in RISKY_KEYS:
        return f"risky key: {args.get('key')}"
    if tool == "type_text":
        m = RISKY_TEXT.search(str(args.get("text", "")))
        if m:
            return f"typed text contains a risky word: '{m.group(0)}'"
    if tool == "open_browser" and RISKY_URL.search(str(args.get("url", ""))):
        return "URL looks like banking/payment/login"
    return ""


def pending_approvals(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=APPROVAL_TTL_S)).replace(microsecond=0).isoformat()
    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM approvals WHERE status='pending' AND created_at>=? ORDER BY id DESC", (cutoff,)).fetchall()
    return [dict(r) for r in rows]


def decide(approval_id: int, approve: bool, db_path: str | Path | None = None) -> dict[str, Any]:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id=?", (int(approval_id),)).fetchone()
        if row is None:
            raise KeyError(f"Approval {approval_id} not found")
        if row["status"] != "pending":
            raise ValueError(f"Approval {approval_id} is already {row['status']}")
        status = "approved" if approve else "denied"
        conn.execute("UPDATE approvals SET status=?, decided_at=? WHERE id=?", (status, utc_now_iso(), int(approval_id)))
        conn.commit()
        return dict(conn.execute("SELECT * FROM approvals WHERE id=?", (int(approval_id),)).fetchone())


def _consume_approval(approval_id: int, tool: str, fp: str, db_path: str | Path | None) -> bool:
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=APPROVAL_TTL_S)).replace(microsecond=0).isoformat()
    with connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE approvals SET status='used' WHERE id=? AND tool=? AND fingerprint=? AND status='approved' AND created_at>=?",
            (int(approval_id), tool, fp, cutoff))
        conn.commit()
        return cur.rowcount == 1


def _rate_ok(db_path: str | Path | None) -> bool:
    since = (datetime.now(timezone.utc) - timedelta(seconds=60)).replace(microsecond=0).isoformat()
    with connect(db_path) as conn:
        n = conn.execute("SELECT COUNT(*) FROM action_log WHERE outcome='allowed' AND created_at>=?", (since,)).fetchone()[0]
    return n < MAX_ACTIONS_PER_MIN


def gate(tool: str, args: dict[str, Any], approval_id: int = 0, task_id: int | None = None,
         db_path: str | Path | None = None) -> str | None:
    """Return None if the action may run, otherwise a message explaining why it was blocked."""
    if is_stopped():
        log_action(tool, args, "blocked:stopped", task_id, db_path)
        return "BLOCKED: kill switch is ON (STOP file). Ask the user to press Resume in the dashboard."
    if not _rate_ok(db_path):
        log_action(tool, args, "blocked:rate_limit", task_id, db_path)
        return f"BLOCKED: more than {MAX_ACTIONS_PER_MIN} actions in a minute. Slow down."
    reason = risk_reason(tool, args)
    if reason:
        fp = _fingerprint(tool, args)
        if approval_id and _consume_approval(approval_id, tool, fp, db_path):
            log_action(tool, args, "allowed:approved", task_id, db_path)
            log_action(tool, args, "allowed", task_id, db_path)
            return None
        with connect(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO approvals (tool, fingerprint, detail, reason, status, created_at) VALUES (?,?,?,?, 'pending', ?)",
                (tool, fp, _detail(tool, args), reason, utc_now_iso()))
            new_id = cur.lastrowid
            conn.commit()
        log_action(tool, args, f"blocked:needs_approval#{new_id}", task_id, db_path)
        return (f"BLOCKED: needs approval ({reason}). Approval #{new_id} is waiting in the dashboard "
                f"(Safety tab). After the user approves, repeat the exact same call with approval_id={new_id}.")
    log_action(tool, args, "allowed", task_id, db_path)
    return None
