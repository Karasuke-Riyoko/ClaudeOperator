"""Phase 5 SQLite-persisted background task queue with concurrency limits."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from workforce.db import connect, utc_now_iso
from workforce.index import analyze_document_flash, ingest_path

VALID_STATUSES = frozenset({"queued", "running", "completed", "scheduled", "failed", "cancelled"})


TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


def _normalize_ts(value: str | None) -> str:
    """Normalize a user-supplied timestamp to UTC ISO-8601 so string comparison is safe."""
    text = (value or "").strip()
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid timestamp '{value}'. Use ISO-8601, e.g. 2026-12-03T18:30:00+05:30.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def format_task_code(task_id: int) -> str:
    """Format integer task ID as TASK-001 style code."""
    return f"TASK-{task_id:03d}"


def _row_to_task(row: sqlite3.Row) -> dict[str, Any]:
    payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
    result = json.loads(row["result_json"]) if row["result_json"] else None
    return {
        "id": row["id"],
        "code": format_task_code(row["id"]),
        "title": row["title"],
        "task_type": row["task_type"],
        "description": row["description"],
        "status": row["status"],
        "priority": row["priority"],
        "concurrency_group": row["concurrency_group"],
        "schedule_expr": row["schedule_expr"],
        "next_run_at": row["next_run_at"],
        "payload": payload,
        "result": result,
        "error_text": row["error_text"],
        "started_at": row["started_at"],
        "completed_at": row["completed_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _append_log(conn: sqlite3.Connection, task_id: int, status: str, message: str, now: str) -> None:
    conn.execute(
        "INSERT INTO task_logs (task_id, status, message, created_at) VALUES (?, ?, ?, ?)",
        (task_id, status, message, now),
    )


def create_task(
    title: str,
    task_type: str = "general",
    description: str = "",
    status: str = "queued",
    priority: int = 5,
    concurrency_group: str = "default",
    schedule_expr: str = "",
    next_run_at: str = "",
    payload: dict[str, Any] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create and persist a background task in SQLite."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Task title cannot be empty.")
    norm_status = status.strip().lower()
    if norm_status not in VALID_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Valid: {', '.join(sorted(VALID_STATUSES))}")

    clamped_priority = max(1, min(10, int(priority)))
    payload_str = json.dumps(payload or {}, ensure_ascii=False)
    next_run_norm = _normalize_ts(next_run_at)
    now = utc_now_iso()
    started_at = now if norm_status == "running" else ""
    completed_at = now if norm_status in {"completed", "failed", "cancelled"} else ""

    with connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO tasks (
                title, task_type, description, status, priority, concurrency_group,
                schedule_expr, next_run_at, payload_json, started_at, completed_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_title,
                task_type.strip() or "general",
                description.strip(),
                norm_status,
                clamped_priority,
                concurrency_group.strip() or "default",
                schedule_expr.strip(),
                next_run_norm,
                payload_str,
                started_at,
                completed_at,
                now,
                now,
            ),
        )
        task_id = int(cur.lastrowid)
        _append_log(conn, task_id, norm_status, f"Created task ({norm_status}).", now)
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        conn.commit()
    return _row_to_task(row)


def get_task(task_id: int, db_path: str | Path | None = None) -> dict[str, Any]:
    """Fetch a single task and its recent status logs."""
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise ValueError(f"Task id {task_id} not found.")
        logs = conn.execute(
            "SELECT status, message, created_at FROM task_logs WHERE task_id = ? ORDER BY id DESC LIMIT 20",
            (task_id,),
        ).fetchall()
    task = _row_to_task(row)
    task["logs"] = [dict(entry) for entry in logs]
    return task


def list_tasks(
    status: str | None = None,
    task_type: str | None = None,
    limit: int = 50,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """List persisted tasks filtered optionally by status or task_type."""
    clauses: list[str] = []
    params: list[Any] = []
    if status and status.strip():
        norm_status = status.strip().lower()
        if norm_status not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{status}'. Valid: {', '.join(sorted(VALID_STATUSES))}")
        clauses.append("status = ?")
        params.append(norm_status)
    if task_type and task_type.strip():
        clauses.append("task_type = ?")
        params.append(task_type.strip())

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(limit, 200)))

    with connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM tasks
            {where_sql}
            ORDER BY
                CASE status
                    WHEN 'running' THEN 0
                    WHEN 'queued' THEN 1
                    WHEN 'scheduled' THEN 2
                    WHEN 'failed' THEN 3
                    WHEN 'completed' THEN 4
                    ELSE 5
                END,
                priority ASC,
                id ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
    return [_row_to_task(row) for row in rows]


def recover_stale_tasks(stale_minutes: int = 120, db_path: str | Path | None = None) -> list[int]:
    """Re-queue 'running' tasks untouched for stale_minutes (crashed workers must not hold slots forever)."""
    if stale_minutes <= 0:
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=stale_minutes)).replace(microsecond=0).isoformat()
    now = utc_now_iso()
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id FROM tasks WHERE status = 'running' AND updated_at < ?", (cutoff,)
        ).fetchall()
        ids = [int(r["id"]) for r in rows]
        for task_id in ids:
            conn.execute(
                "UPDATE tasks SET status = 'queued', updated_at = ? WHERE id = ? AND status = 'running'",
                (now, task_id),
            )
            _append_log(conn, task_id, "queued", f"Re-queued: no update for {stale_minutes} min (stale worker).", now)
        conn.commit()
    return ids


def claim_next_task(
    max_concurrent: int = 2,
    concurrency_group: str | None = None,
    include_due_scheduled: bool = True,
    stale_minutes: int = 120,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Atomically claim the next queued or due scheduled task if under max_concurrent."""
    recover_stale_tasks(stale_minutes, db_path=db_path)
    cap = max(1, int(max_concurrent))
    group = (concurrency_group or "").strip() or "default"
    now = utc_now_iso()

    with connect(db_path) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            running_count = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE status = 'running' AND concurrency_group = ?",
                (group,),
            ).fetchone()[0]
            if running_count >= cap:
                conn.execute("ROLLBACK")
                return {
                    "claimed": False,
                    "reason": f"Concurrency limit reached ({running_count}/{cap} running in '{group}').",
                    "running_count": running_count,
                    "max_concurrent": cap,
                    "task": None,
                }

            if include_due_scheduled:
                candidate = conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE concurrency_group = ?
                      AND (
                          status = 'queued'
                          OR (status = 'scheduled' AND next_run_at != '' AND next_run_at <= ?)
                      )
                    ORDER BY priority ASC, id ASC
                    LIMIT 1
                    """,
                    (group, now),
                ).fetchone()
            else:
                candidate = conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE concurrency_group = ? AND status = 'queued'
                    ORDER BY priority ASC, id ASC
                    LIMIT 1
                    """,
                    (group,),
                ).fetchone()

            if candidate is None:
                conn.execute("ROLLBACK")
                return {
                    "claimed": False,
                    "reason": "No eligible queued or due scheduled tasks.",
                    "running_count": running_count,
                    "max_concurrent": cap,
                    "task": None,
                }

            conn.execute(
                """
                UPDATE tasks
                SET status = 'running',
                    started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, now, candidate["id"]),
            )
            _append_log(
                conn,
                candidate["id"],
                "running",
                f"Claimed for execution ({running_count + 1}/{cap} active in '{group}').",
                now,
            )
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (candidate["id"],)).fetchone()
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    return {
        "claimed": True,
        "running_count": running_count + 1,
        "max_concurrent": cap,
        "task": _row_to_task(updated),
    }


def update_task_status(
    task_id: int,
    status: str,
    result: dict[str, Any] | list[Any] | str | None = None,
    error_text: str = "",
    note: str = "",
    next_run_at: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Transition a persisted task's status and store optional result or error."""
    norm_status = status.strip().lower()
    if norm_status not in VALID_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Valid: {', '.join(sorted(VALID_STATUSES))}")

    now = utc_now_iso()
    with connect(db_path) as conn:
        existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if existing is None:
            raise ValueError(f"Task id {task_id} not found.")

        if existing["status"] in TERMINAL_STATUSES and norm_status not in {"queued", "scheduled", existing["status"]}:
            raise ValueError(
                f"Task {task_id} is already {existing['status']}; it can only be re-queued, not moved to '{norm_status}'."
            )

        result_json = existing["result_json"]
        if result is not None:
            result_json = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)

        started_at = existing["started_at"]
        if norm_status == "running" and not started_at:
            started_at = now

        completed_at = existing["completed_at"]
        if norm_status in {"completed", "failed", "cancelled"}:
            completed_at = now
        elif norm_status in {"queued", "running", "scheduled"}:
            completed_at = ""

        next_run_val = existing["next_run_at"] if next_run_at is None else _normalize_ts(next_run_at)
        err_val = error_text.strip() if error_text else existing["error_text"]
        if norm_status == "completed" and not error_text:
            err_val = ""

        conn.execute(
            """
            UPDATE tasks
            SET status = ?, result_json = ?, error_text = ?,
                started_at = ?, completed_at = ?, next_run_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (norm_status, result_json, err_val, started_at, completed_at, next_run_val, now, task_id),
        )
        log_msg = note.strip() or (f"Failed: {err_val}" if err_val and norm_status == "failed" else f"Status -> {norm_status}.")
        _append_log(conn, task_id, norm_status, log_msg, now)
        updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        conn.commit()

    return _row_to_task(updated)


def run_doc_batch_task(
    target_path: str | Path,
    title: str | None = None,
    recursive: bool = True,
    force: bool = False,
    analyze_flash: bool = False,
    max_analyze: int = 10,
    max_concurrent: int = 2,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create, execute, and complete a deterministic document-batch task.

    Respects the concurrency cap: when max_concurrent tasks are already running the
    batch is queued instead of run, so it cannot bypass the limit.
    """
    from workforce import validate_ingest_path

    resolved = str(validate_ingest_path(target_path))
    running = len(list_tasks(status="running", limit=1000, db_path=db_path))
    if running >= max(1, int(max_concurrent)):
        return create_task(
            title=title or f"Ingest documents from {Path(resolved).name}",
            task_type="doc_batch",
            description=f"Queued: concurrency cap reached ({running} running).",
            status="queued",
            payload={"target_path": resolved, "recursive": recursive, "force": force, "analyze_flash": analyze_flash},
            db_path=db_path,
        )
    task = create_task(
        title=title or f"Ingest documents from {Path(resolved).name}",
        task_type="doc_batch",
        description=f"Local Phase 4 extraction and FTS5 indexing for {resolved}",
        status="running",
        payload={"target_path": resolved, "recursive": recursive, "force": force, "analyze_flash": analyze_flash},
        db_path=db_path,
    )
    try:
        ingest_summary = ingest_path(resolved, recursive=recursive, force=force, db_path=db_path)
        doc_ids = list(dict.fromkeys(ingest_summary.get("document_ids", [])))
        flash_results: list[dict[str, Any]] = []
        if analyze_flash:
            for doc_id in doc_ids[: max(0, int(max_analyze))]:
                flash_results.append(analyze_document_flash(doc_id, db_path=db_path))

        result_payload = {
            "ingest": {k: v for k, v in ingest_summary.items() if k != "document_ids"},
            "document_count": len(doc_ids),
            "document_ids": doc_ids[:200],
            "flash_analyzed": flash_results,
        }
        return update_task_status(
            task["id"],
            status="completed",
            result=result_payload,
            note=f"Processed {result_payload['document_count']} file(s).",
            db_path=db_path,
        )
    except Exception as exc:
        return update_task_status(
            task["id"],
            status="failed",
            error_text=str(exc),
            db_path=db_path,
        )
