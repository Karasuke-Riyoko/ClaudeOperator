"""Worker loop: claim a task, run its handler with limits, save the result.

Safety limits (per task): max_steps (model calls), max_retries, timeout_s.
Kill switch: create an empty file named STOP in the data folder, or press Ctrl+C.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Callable

from workforce import DEFAULT_DATA_DIR
from workforce.router import route
from workforce.tasks import claim_next_task, update_task_status

STOP_FILE = DEFAULT_DATA_DIR / "STOP"


class StepLimit(RuntimeError):
    pass


class Context:
    """Passed to handlers; counts model calls so a task cannot loop forever."""

    def __init__(self, task: dict[str, Any], max_steps: int, db_path: str | Path | None, tiers: list | None,
                 deadline: float | None = None):
        self.task, self.max_steps, self.db_path, self.tiers, self.steps = task, max_steps, db_path, tiers, 0
        self.deadline = deadline

    def ask(self, prompt: str, check: Callable[[str], bool] | None = None) -> dict[str, Any]:
        self.steps += 1
        if self.steps > self.max_steps:
            raise StepLimit(f"max_steps ({self.max_steps}) exceeded")
        return route(prompt, check=check, tiers=self.tiers, task_id=self.task["id"], db_path=self.db_path,
                     task_type=self.task.get("task_type"))


def handle_doc_batch(ctx: Context) -> dict[str, Any]:
    from workforce import validate_ingest_path
    from workforce.index import ingest_path

    p = ctx.task["payload"]
    target = validate_ingest_path(p.get("target_path") or "")
    summary = ingest_path(target, recursive=bool(p.get("recursive", True)), force=bool(p.get("force", False)), db_path=ctx.db_path)
    return {"ingest": {k: v for k, v in summary.items() if k != "document_ids"}, "document_count": len(summary.get("document_ids", []))}


def handle_prompt(ctx: Context) -> dict[str, Any]:
    from workforce.briefs import build_brief

    prompt, check = build_brief(ctx.task["payload"], ctx.task.get("description") or "", ctx.db_path)
    r = ctx.ask(prompt, check=check)
    return {"answer": r["text"], "provider": r["provider"], "model": r["model"], "tokens": r["tokens"]}


def handle_computer(ctx: Context) -> dict[str, Any]:
    """Eyes+hands loop: the local vision model operates the PC toward a goal (every action via safety.gate)."""
    from workforce.computer_agent import run_goal

    p = ctx.task["payload"] or {}
    if p.get("recipe") == "notepad_pilot":
        from workforce.notepad_pilot import run_pilot
        return run_pilot(ctx.task["id"], ctx.deadline)
    goal = p.get("goal") or ctx.task.get("description") or ctx.task["title"]
    r = run_goal(goal, max_steps=int(p.get("max_steps", 25)), task_id=ctx.task["id"], deadline=ctx.deadline)
    if r["status"] != "completed":
        raise RuntimeError(f"computer run {r['run_id']} {r['status']}: {r.get('result')}")
    return {"run_id": r["run_id"], "result": r.get("result"), "steps": len(r["steps"])}


HANDLERS: dict[str, Callable[[Context], dict[str, Any]]] = {
    "computer": handle_computer,
    "doc_batch": handle_doc_batch,
    "general": handle_prompt,
    "research": handle_prompt,
    "code_review": handle_prompt,
    "monitor": handle_prompt,
    "reasoning": handle_prompt,
    "writing": handle_prompt,
}


def run_once(db_path: str | Path | None = None, max_concurrent: int = 2, max_steps: int = 5, max_retries: int = 2,
             timeout_s: int = 300, handlers: dict | None = None, tiers: list | None = None) -> dict[str, Any]:
    claim = claim_next_task(max_concurrent=max_concurrent, db_path=db_path)
    if not claim.get("claimed"):
        return {"ran": False, "reason": claim.get("reason", "nothing to run")}
    task = claim["task"]
    handler = (handlers or HANDLERS).get(task["task_type"])
    if handler is None:
        return {"ran": True, "task": update_task_status(task["id"], "failed", error_text=f"No handler for type '{task['task_type']}'", db_path=db_path)}
    if task["task_type"] == "computer":
        # Keep the task claimed until the handler exits. A desktop action is unsafe to replay.
        ctx = Context(task, max_steps, db_path, tiers, time.monotonic() + timeout_s)
        try:
            result = handler(ctx)
        except Exception as exc:
            return {"ran": True, "task": update_task_status(task["id"], "failed", error_text=str(exc), db_path=db_path)}
        return {"ran": True, "task": update_task_status(task["id"], "completed", result=result, db_path=db_path)}
    last = ""
    for attempt in range(1, max_retries + 2):
        ctx = Context(task, max_steps, db_path, tiers)
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            result = pool.submit(handler, ctx).result(timeout=timeout_s)
            return {"ran": True, "task": update_task_status(task["id"], "completed", result=result, note=f"attempt {attempt}, {ctx.steps} model call(s)", db_path=db_path)}
        except FutureTimeout:
            last = f"timed out after {timeout_s}s"
            break  # a hung handler is not retried
        except (StepLimit, ValueError) as exc:
            last = str(exc)
            break  # retrying will not help
        except Exception as exc:
            last = str(exc)
            time.sleep(min(2 ** attempt, 10))
        finally:
            pool.shutdown(wait=False)
    return {"ran": True, "task": update_task_status(task["id"], "failed", error_text=last, db_path=db_path)}


def run_loop(interval_s: float = 5.0, **kwargs: Any) -> None:
    print(f"Worker running. Stop with Ctrl+C or by creating {STOP_FILE}")
    from workforce.safety import is_stopped
    while not is_stopped():
        try:
            out = run_once(**kwargs)
        except Exception as exc:
            print(f"worker error: {exc}")
            out = {"ran": False}
        if out["ran"]:
            t = out["task"]
            print(f"{t['code']} -> {t['status']} {t.get('error_text') or ''}")
        else:
            time.sleep(interval_s)
    print("STOP file found - worker stopped.")
