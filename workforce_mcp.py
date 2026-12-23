"""Local MCP server exposing Phase 4 document intelligence and Phase 5 task queue tools."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from workforce import DEFAULT_WORKSPACE_DIR, list_ingest_entries, resolve_ingest_path, validate_ingest_path
from workforce.agents import discover_local_agents
from workforce.index import (
    DEFAULT_FLASH_MODEL,
    analyze_document_flash,
    get_document_excerpt,
    get_document_stats,
    ingest_path,
    search_documents,
)
from workforce.tasks import (
    claim_next_task,
    create_task,
    get_task,
    list_tasks,
    run_doc_batch_task,
    update_task_status,
)

mcp = FastMCP("Workforce Intelligence")


def _parse_optional_json(raw: str) -> Any:
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _resolve_target_path(raw_path: str) -> Path:
    """Resolve relative paths inside ~/ClaudeOperator/workspace; absolute paths must be in an allowed root."""
    candidate = Path((raw_path or ".").strip() or ".").expanduser()
    if not candidate.is_absolute():
        candidate = DEFAULT_WORKSPACE_DIR / candidate
    return validate_ingest_path(candidate)


@mcp.tool()
def ingest_documents(path: str, recursive: bool = True, force: bool = False) -> dict[str, Any]:
    """Extract PDF, DOCX, TXT, HTML, and CSV files locally into SQLite + FTS5 with SHA-256 caching/dedup."""
    return ingest_path(_resolve_target_path(path), recursive=recursive, force=force)


@mcp.tool()
def list_allowed_documents(root: str, relative: str = "") -> dict[str, Any]:
    """Browse supported documents in the user's permitted Desktop or Downloads folders."""
    return list_ingest_entries(root.strip().lower(), relative)


@mcp.tool()
def ingest_allowed_document(root: str, relative: str, recursive: bool = False, force: bool = False) -> dict[str, Any]:
    """Index one selected file or folder under Desktop/Downloads; paths outside those roots are rejected."""
    target = resolve_ingest_path(root.strip().lower(), relative)
    return ingest_path(target, recursive=recursive, force=force)


@mcp.tool()
def search_documents_fts(query: str, limit: int = 10, doc_type: str = "") -> list[dict[str, Any]]:
    """Search indexed documents via SQLite FTS5, returning ranked snippets and metadata."""
    return search_documents(query, limit=limit, doc_type=doc_type or None)


@mcp.tool()
def get_document_excerpt_tool(
    doc_id: int,
    query: str = "",
    max_chars: int = 2500,
    include_tables: bool = False,
) -> dict[str, Any]:
    """Fetch a bounded, query-centered excerpt and cached summary instead of the entire document."""
    return get_document_excerpt(
        doc_id,
        query=query or None,
        max_chars=max_chars,
        include_tables=include_tables,
    )


@mcp.tool()
def get_index_stats() -> dict[str, Any]:
    """Return local document cache, deduplication, and summary counts."""
    return get_document_stats()


@mcp.tool()
def analyze_document_with_flash(
    doc_id: int,
    model: str = DEFAULT_FLASH_MODEL,
    force: bool = False,
) -> dict[str, Any]:
    """Extract structured findings using Gemini Flash (requires GEMINI_API_KEY) and cache by SHA-256."""
    return analyze_document_flash(doc_id, model=model, force=force)


@mcp.tool()
def create_workforce_task(
    title: str,
    task_type: str = "general",
    description: str = "",
    status: str = "queued",
    priority: int = 5,
    concurrency_group: str = "default",
    schedule_expr: str = "",
    next_run_at: str = "",
    payload_json: str = "{}",
) -> dict[str, Any]:
    """Create and persist a queued or scheduled background task in SQLite."""
    parsed = _parse_optional_json(payload_json)
    payload = parsed if isinstance(parsed, dict) else {"raw": parsed}
    return create_task(
        title=title,
        task_type=task_type,
        description=description,
        status=status,
        priority=priority,
        concurrency_group=concurrency_group,
        schedule_expr=schedule_expr,
        next_run_at=next_run_at,
        payload=payload,
    )


@mcp.tool()
def list_workforce_tasks(status: str = "", task_type: str = "", limit: int = 25) -> list[dict[str, Any]]:
    """List persisted background tasks ordered by status and priority."""
    return list_tasks(status=status or None, task_type=task_type or None, limit=limit)


@mcp.tool()
def get_workforce_task(task_id: int) -> dict[str, Any]:
    """Return full details and status history logs for a persisted task."""
    return get_task(task_id)


@mcp.tool()
def claim_next_workforce_task(max_concurrent: int = 2, concurrency_group: str = "default") -> dict[str, Any]:
    """Atomically claim the next eligible task while enforcing a strict max_concurrent limit."""
    return claim_next_task(max_concurrent=max_concurrent, concurrency_group=concurrency_group)


@mcp.tool()
def update_workforce_task(
    task_id: int,
    status: str,
    result_json: str = "",
    error_text: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Update a background task status (queued, running, completed, scheduled, failed, cancelled)."""
    return update_task_status(
        task_id=task_id,
        status=status,
        result=_parse_optional_json(result_json),
        error_text=error_text,
        note=note,
    )


@mcp.tool()
def run_document_batch_task(
    target_path: str = ".",
    title: str = "",
    recursive: bool = True,
    force: bool = False,
    analyze_flash: bool = False,
) -> dict[str, Any]:
    """Execute a tracked SQLite task to ingest a file or folder via Phase 4 extraction."""
    return run_doc_batch_task(
        target_path=_resolve_target_path(target_path),
        title=title or None,
        recursive=recursive,
        force=force,
        analyze_flash=analyze_flash,
    )


@mcp.tool()
def list_device_agents(include_versions: bool = True) -> list[dict[str, Any]]:
    """Discover AI agents and CLIs installed on this Windows device without reading credentials."""
    return discover_local_agents(include_versions=include_versions)


if __name__ == "__main__":
    mcp.run(transport="stdio")
