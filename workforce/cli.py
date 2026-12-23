"""Command-line interface for Phase 4 document pipeline and Phase 5 task queue."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from workforce.agents import discover_local_agents
from workforce.dashboard import serve_dashboard
from workforce.index import (
    DEFAULT_FLASH_MODEL,
    analyze_document_flash,
    get_document_excerpt,
    get_document_stats,
    ingest_path,
    search_documents,
)
from workforce.tasks import (
    VALID_STATUSES,
    claim_next_task,
    create_task,
    get_task,
    list_tasks,
    run_doc_batch_task,
    update_task_status,
)


def _parse_json_arg(raw: str) -> Any:
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="workforce",
        description="Local document intelligence (Phase 4) and SQLite task queue (Phase 5).",
    )
    parser.add_argument("--db", default=None, help="Override SQLite database path.")
    sub = parser.add_subparsers(dest="domain", required=True)

    # --- docs ---
    docs_parser = sub.add_parser("docs", help="Document extraction, caching, FTS5 search, and Flash analysis.")
    docs_sub = docs_parser.add_subparsers(dest="action", required=True)

    p_ingest = docs_sub.add_parser("ingest", help="Extract and index a file or folder.")
    p_ingest.add_argument("path", help="File or directory path.")
    p_ingest.add_argument("--no-recursive", action="store_true", help="Do not recurse into subdirectories.")
    p_ingest.add_argument("--force", action="store_true", help="Re-extract even if cached by mtime/SHA-256.")

    p_search = docs_sub.add_parser("search", help="Search indexed documents via SQLite FTS5.")
    p_search.add_argument("query", help="Search query.")
    p_search.add_argument("--limit", type=int, default=10, help="Max results (default 10).")
    p_search.add_argument("--type", dest="doc_type", default=None, help="Filter by type (pdf, docx, txt, html, csv).")

    p_show = docs_sub.add_parser("show", help="Fetch compact metadata and excerpt for a document.")
    p_show.add_argument("doc_id", type=int, help="Document ID.")
    p_show.add_argument("--query", default=None, help="Optional query to center the excerpt around.")
    p_show.add_argument("--max-chars", type=int, default=2500, help="Maximum excerpt characters.")
    p_show.add_argument("--tables", action="store_true", help="Include preview of extracted tables.")

    docs_sub.add_parser("stats", help="Show index and deduplication statistics.")

    p_analyze = docs_sub.add_parser("analyze", help="Extract structured findings via Gemini Flash (uses GEMINI_API_KEY).")
    p_analyze.add_argument("doc_id", type=int, help="Document ID.")
    p_analyze.add_argument("--model", default=DEFAULT_FLASH_MODEL, help=f"Model name (default {DEFAULT_FLASH_MODEL}).")
    p_analyze.add_argument("--force", action="store_true", help="Re-run even if cached.")

    # --- tasks ---
    tasks_parser = sub.add_parser("tasks", help="SQLite-persisted background task queue.")
    tasks_sub = tasks_parser.add_subparsers(dest="action", required=True)

    p_add = tasks_sub.add_parser("add", help="Create a new task.")
    p_add.add_argument("title", help="Short task title.")
    p_add.add_argument("--type", dest="task_type", default="general", help="Task category (research, doc_batch, code_review, monitor).")
    p_add.add_argument("--description", default="", help="Task details.")
    p_add.add_argument("--status", default="queued", choices=sorted(VALID_STATUSES), help="Initial status.")
    p_add.add_argument("--priority", type=int, default=5, help="Priority 1 (highest) to 10 (lowest).")
    p_add.add_argument("--group", dest="concurrency_group", default="default", help="Concurrency group.")
    p_add.add_argument("--schedule", dest="schedule_expr", default="", help="Schedule expression (for scheduled tasks).")
    p_add.add_argument("--next-run", dest="next_run_at", default="", help="ISO-8601 UTC timestamp for next scheduled run.")
    p_add.add_argument("--payload", default="{}", help="JSON payload string.")

    p_list = tasks_sub.add_parser("list", help="List tasks.")
    p_list.add_argument("--status", default=None, choices=sorted(VALID_STATUSES), help="Filter by status.")
    p_list.add_argument("--limit", type=int, default=50, help="Maximum rows.")

    p_tshow = tasks_sub.add_parser("show", help="Show one task and its status logs.")
    p_tshow.add_argument("task_id", type=int, help="Task ID.")

    p_claim = tasks_sub.add_parser("claim", help="Atomically claim the next ready task respecting concurrency limit.")
    p_claim.add_argument("--max-concurrent", type=int, default=2, help="Max concurrent running tasks.")
    p_claim.add_argument("--group", dest="concurrency_group", default=None, help="Optional concurrency group.")

    p_update = tasks_sub.add_parser("update", help="Update task status.")
    p_update.add_argument("task_id", type=int, help="Task ID.")
    p_update.add_argument("--status", required=True, choices=sorted(VALID_STATUSES), help="New status.")
    p_update.add_argument("--result", default="", help="JSON result or summary string.")
    p_update.add_argument("--error", default="", help="Error details if failed.")
    p_update.add_argument("--note", default="", help="Log message.")

    p_batch = tasks_sub.add_parser("run-doc-batch", help="Track and run a document ingestion batch as a task.")
    p_batch.add_argument("path", help="File or folder path.")
    p_batch.add_argument("--title", default="", help="Optional task title.")
    p_batch.add_argument("--no-recursive", action="store_true", help="Do not recurse into subdirectories.")
    p_batch.add_argument("--force", action="store_true", help="Force re-extraction.")

    # --- dashboard ---
    dash_parser = sub.add_parser("dashboard", help="Launch local Workforce Mission Control web UI.")
    dash_parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1).")
    dash_parser.add_argument("--port", type=int, default=8765, help="Bind port (default 8765).")
    dash_parser.add_argument("--open", action="store_true", help="Open dashboard URL in default browser.")

    # --- worker ---
    w = sub.add_parser("worker", help="Run queued tasks (local model first, caps on steps/retries/time).")
    w.add_argument("--once", action="store_true", help="Run at most one task, then exit.")
    w.add_argument("--interval", type=float, default=5.0, help="Seconds to wait when the queue is empty.")
    w.add_argument("--max-steps", type=int, default=5, help="Max model calls per task.")
    w.add_argument("--max-retries", type=int, default=2, help="Retries after a failed attempt.")
    w.add_argument("--timeout", type=int, default=300, help="Seconds before a task is failed as hung.")

    b = sub.add_parser("backup", help="Back up the SQLite database (keeps the newest N).")
    b.add_argument("--keep", type=int, default=10, help="How many backups to keep.")

    sub.add_parser("usage", help="Show today's token usage and remaining cloud budget.")

    # --- eyes + hands ---
    pc = sub.add_parser("computer", help="Let the local vision agent operate the PC toward a goal.")
    pc.add_argument("goal")
    pc.add_argument("--max-steps", type=int, default=25)
    pb = sub.add_parser("bridge", help="Serve the universal Eyes+Hands HTTP API for any AI tool.")
    pb.add_argument("--port", type=int, default=8770)
    sub.add_parser("setup", help="Check the AI workplace (venv, Ollama, models, ai work services) and write a report.")
    sub.add_parser("runs", help="List recent computer-agent runs.")

    # --- agents ---
    agents_parser = sub.add_parser("agents", help="Discover AI agents installed on this Windows device.")
    agents_sub = agents_parser.add_subparsers(dest="action", required=True)
    p_alist = agents_sub.add_parser("list", help="List detected local AI agents and CLIs.")
    p_alist.add_argument("--no-versions", action="store_true", help="Skip CLI --version probes.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    db_path = args.db

    if args.domain == "docs":
        if args.action == "ingest":
            output = ingest_path(args.path, recursive=not args.no_recursive, force=args.force, db_path=db_path)
        elif args.action == "search":
            output = search_documents(args.query, limit=args.limit, doc_type=args.doc_type, db_path=db_path)
        elif args.action == "show":
            output = get_document_excerpt(
                args.doc_id,
                query=args.query,
                max_chars=args.max_chars,
                include_tables=args.tables,
                db_path=db_path,
            )
        elif args.action == "stats":
            output = get_document_stats(db_path=db_path)
        elif args.action == "analyze":
            output = analyze_document_flash(args.doc_id, model=args.model, force=args.force, db_path=db_path)
        else:
            parser.error(f"Unknown docs action: {args.action}")
            return 2
    elif args.domain == "tasks":
        if args.action == "add":
            payload = _parse_json_arg(args.payload)
            if not isinstance(payload, dict):
                payload = {"raw": payload}
            output = create_task(
                title=args.title,
                task_type=args.task_type,
                description=args.description,
                status=args.status,
                priority=args.priority,
                concurrency_group=args.concurrency_group,
                schedule_expr=args.schedule_expr,
                next_run_at=args.next_run_at,
                payload=payload,
                db_path=db_path,
            )
        elif args.action == "list":
            output = list_tasks(status=args.status, limit=args.limit, db_path=db_path)
        elif args.action == "show":
            output = get_task(args.task_id, db_path=db_path)
        elif args.action == "claim":
            output = claim_next_task(
                max_concurrent=args.max_concurrent,
                concurrency_group=args.concurrency_group,
                db_path=db_path,
            )
        elif args.action == "update":
            result = _parse_json_arg(args.result) if args.result else None
            output = update_task_status(
                args.task_id,
                status=args.status,
                result=result,
                error_text=args.error,
                note=args.note,
                db_path=db_path,
            )
        elif args.action == "run-doc-batch":
            output = run_doc_batch_task(
                args.path,
                title=args.title or None,
                recursive=not args.no_recursive,
                force=args.force,
                db_path=db_path,
            )
        else:
            parser.error(f"Unknown tasks action: {args.action}")
            return 2
    elif args.domain == "dashboard":
        serve_dashboard(host=args.host, port=args.port, db_path=db_path, open_browser=args.open)
        return 0
    elif args.domain == "worker":
        from workforce.worker import run_loop, run_once
        limits = dict(max_steps=args.max_steps, max_retries=args.max_retries, timeout_s=args.timeout, db_path=db_path)
        if args.once:
            output = run_once(**limits)
        else:
            run_loop(interval_s=args.interval, **limits)
            return 0
    elif args.domain == "backup":
        from workforce.backup import backup_db
        output = backup_db(db_path, keep=args.keep)
    elif args.domain == "usage":
        from workforce.usage import usage_summary
        output = usage_summary(db_path)
    elif args.domain == "computer":
        from workforce.computer_agent import run_goal
        output = run_goal(args.goal, max_steps=args.max_steps)
    elif args.domain == "bridge":
        from workforce.bridge import serve
        serve(port=args.port)
        return 0
    elif args.domain == "setup":
        from workforce.setup_wizard import run_checks, write_report
        output = run_checks()
        output["report"] = write_report(output)
    elif args.domain == "runs":
        from workforce.computer_agent import list_runs
        output = list_runs()
    elif args.domain == "agents":
        if args.action == "list":
            output = discover_local_agents(include_versions=not args.no_versions)
        else:
            parser.error(f"Unknown agents action: {args.action}")
            return 2
    else:
        parser.error(f"Unknown domain: {args.domain}")
        return 2

    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
