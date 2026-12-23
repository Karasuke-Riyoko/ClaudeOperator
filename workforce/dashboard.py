"""Local Mission Control web dashboard and JSON API for Phase 4 & Phase 5."""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import shutil
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from workforce import safety
from workforce import DEFAULT_WORKSPACE_DIR, allowed_ingest_roots, list_ingest_entries, resolve_ingest_path, validate_ingest_path
from workforce.agents import discover_local_agents
from workforce.computer_agent import get_run, list_runs, run_file
from workforce.db import connect
from workforce.usage import usage_summary
from workforce.index import (
    analyze_document_flash,
    document_stats,
    get_document_excerpt,
    ingest_path,
    search_documents,
)
from workforce.tasks import (
    claim_next_task,
    create_task,
    get_task,
    list_tasks,
    update_task_status,
)

DEFAULT_MCP_CONFIG = Path.home() / ".gemini" / "config" / "mcp_config.json"


def _check_mcp_servers(config_path: Path | None = None) -> list[dict[str, Any]]:
    target = config_path or DEFAULT_MCP_CONFIG
    if not target.is_file():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        return [{"name": "mcp_config.json", "status": "error", "detail": str(exc)}]

    servers: list[dict[str, Any]] = []
    for name, entry in (raw.get("mcpServers") or {}).items():
        command = str(entry.get("command") or "").strip()
        args = [str(a) for a in (entry.get("args") or [])]
        cmd_ok = bool(command) and (Path(command).is_file() or shutil.which(command) is not None)
        script_missing = [
            a for a in args if (":" in a or "\\" in a or a.endswith(".py")) and not Path(a).exists()
        ]
        status = "ready" if cmd_ok and not script_missing else "degraded"
        detail = command if cmd_ok else f"Missing command: {command}"
        if script_missing:
            detail = f"Missing target: {script_missing[0]}"
        servers.append(
            {
                "name": name,
                "status": status,
                "command": command,
                "args": args,
                "detail": detail,
            }
        )
    return servers


_AGENT_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_AGENT_CACHE_TTL = 30.0


def cached_agents(refresh: bool = False) -> list[dict[str, Any]]:
    """Agent discovery shells out and scans disks; cache it briefly so polling stays cheap."""
    now = time.monotonic()
    if refresh or _AGENT_CACHE["data"] is None or now - _AGENT_CACHE["at"] > _AGENT_CACHE_TTL:
        _AGENT_CACHE["data"] = discover_local_agents()
        _AGENT_CACHE["at"] = now
    return _AGENT_CACHE["data"]


def get_system_status(db_path: str | Path | None = None, refresh_agents: bool = False) -> dict[str, Any]:
    """Collect real health, dependency, MCP, document, and task queue metrics."""
    doc_stats = document_stats(db_path=db_path)
    with connect(db_path) as conn:
        status_rows = conn.execute(
            "SELECT status, COUNT(*) AS count FROM tasks GROUP BY status"
        ).fetchall()
    task_counts = {row["status"]: int(row["count"]) for row in status_rows}

    deps = {
        "pymupdf": importlib.util.find_spec("pymupdf") is not None,
        "python_docx": importlib.util.find_spec("docx") is not None,
        "google_genai": importlib.util.find_spec("google.genai") is not None,
        "mcp": importlib.util.find_spec("mcp") is not None,
    }
    has_gemini_key = bool((os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip())

    return {
        "workspace_dir": str(DEFAULT_WORKSPACE_DIR),
        "documents": doc_stats,
        "tasks": {
            "total": sum(task_counts.values()),
            "counts": task_counts,
        },
        "dependencies": deps,
        "gemini_flash_ready": deps["google_genai"] and has_gemini_key,
        "gemini_api_key_set": has_gemini_key,
        "mcp_servers": _check_mcp_servers(),
        "agents": cached_agents(refresh_agents),
        "usage": usage_summary(db_path),
        "allowed_ingest_roots": [str(r) for r in allowed_ingest_roots()],
    }


def list_recent_documents(limit: int = 25, doc_type: str | None = None, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """List recently indexed canonical documents without returning full extracted text."""
    capped = max(1, min(limit, 100))
    sql = """
        SELECT id, file_name, source_path, doc_type, title, page_count, table_count,
               char_count, summary_json, updated_at
        FROM documents
        WHERE dedup_of_id IS NULL
    """
    params: list[Any] = []
    if doc_type:
        sql += " AND doc_type = ?"
        params.append(doc_type.lower().strip())
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(capped)

    with connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [
        {
            "id": row["id"],
            "file_name": row["file_name"],
            "source_path": row["source_path"],
            "doc_type": row["doc_type"],
            "title": row["title"],
            "page_count": row["page_count"],
            "table_count": row["table_count"],
            "char_count": row["char_count"],
            "has_flash_summary": bool(row["summary_json"]),
            "updated_at": row["updated_at"],
            "snippet": "",
        }
        for row in rows
    ]


DASHBOARD_HTML_PATH = Path(__file__).with_name("dashboard.html")


def _load_dashboard_html() -> str:
    return DASHBOARD_HTML_PATH.read_text(encoding="utf-8")


def create_app_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    db_path: str | Path | None = None,
) -> ThreadingHTTPServer:
    """Create a configured Mission Control HTTP server bound to host:port."""

    token = secrets.token_urlsafe(24)
    bound_port = {"value": port}

    class WorkforceHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self) -> bool:
            """Reject DNS-rebinding: only loopback Host headers are served."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
            return host in {"127.0.0.1", "localhost", "::1"}

        def _post_allowed(self) -> str | None:
            """Return an error message when a POST fails CSRF-style checks, else None."""
            if not self._host_ok():
                return "Forbidden host."
            origin = self.headers.get("Origin")
            if origin:
                o_host = urlparse(origin).hostname or ""
                if o_host.lower() not in {"127.0.0.1", "localhost", "::1"}:
                    return "Cross-origin requests are not allowed."
            if "application/json" not in (self.headers.get("Content-Type") or "").lower():
                return "Content-Type must be application/json."
            if not secrets.compare_digest(self.headers.get("X-Workforce-Token") or "", token):
                return "Missing or invalid X-Workforce-Token."
            return None

        def _read_json_body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length.") from exc
            if length < 0:
                raise ValueError("Invalid Content-Length.")
            if length > 1_000_000:
                raise ValueError("Request body exceeds 1 MB limit.")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            parsed = json.loads(raw.decode("utf-8") or "{}")
            return parsed if isinstance(parsed, dict) else {}

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            if not self._host_ok():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host."})
                return
            try:
                if path == "/":
                    self._send_html(_load_dashboard_html().replace("__TOKEN__", token))
                elif path == "/api/status":
                    refresh = qs.get("refresh", ["0"])[0] in {"1", "true"}
                    self._send_json(HTTPStatus.OK, get_system_status(db_path=db_path, refresh_agents=refresh))
                elif path == "/api/safety":
                    self._send_json(HTTPStatus.OK, {
                        "stopped": safety.is_stopped(),
                        "pending": safety.pending_approvals(db_path),
                        "recent": safety.recent_actions(40, db_path),
                    })
                elif path == "/api/runs" or path.startswith("/api/runs/"):
                    origin = self.headers.get("Origin")
                    if ((origin and origin != "http://" + self.headers["Host"])
                            or not secrets.compare_digest(self.headers.get("X-Workforce-Token") or "", token)):
                        self._send_json(HTTPStatus.FORBIDDEN, {"error": "Open Mission Control to review runs."})
                        return
                    parts = path.split("/")
                    try:
                        if path == "/api/runs":
                            self._send_json(HTTPStatus.OK, list_runs())
                        elif len(parts) == 4:
                            self._send_json(HTTPStatus.OK, get_run(parts[3]))
                        elif len(parts) == 5:
                            png = run_file(parts[3], parts[4]).read_bytes()
                            self.send_response(HTTPStatus.OK)
                            self.send_header("Content-Type", "image/png")
                            self.send_header("Cache-Control", "no-store")
                            self.send_header("Content-Length", str(len(png)))
                            self.end_headers()
                            self.wfile.write(png)
                        else:
                            raise FileNotFoundError(path)
                    except FileNotFoundError:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Run or screenshot unavailable."})
                elif path == "/api/agents":
                    self._send_json(HTTPStatus.OK, cached_agents())
                elif path == "/api/docs/stats":
                    self._send_json(HTTPStatus.OK, document_stats(db_path=db_path))
                elif path == "/api/files":
                    root_key = (qs.get("root", [""])[0] or "").strip().lower()
                    relative = (qs.get("relative", [""])[0] or "").strip()
                    self._send_json(HTTPStatus.OK, list_ingest_entries(root_key, relative))
                elif path == "/api/docs/search":
                    q = (qs.get("q", [""])[0] or "").strip()
                    doc_type = (qs.get("doc_type", [""])[0] or "").strip() or None
                    limit = int(qs.get("limit", ["25"])[0])
                    data = (
                        search_documents(q, db_path=db_path, limit=limit, doc_type=doc_type)
                        if q
                        else list_recent_documents(limit=limit, doc_type=doc_type, db_path=db_path)
                    )
                    self._send_json(HTTPStatus.OK, data)
                elif path.startswith("/api/docs/"):
                    doc_id = int(path.removeprefix("/api/docs/"))
                    q = (qs.get("q", [""])[0] or "").strip() or None
                    include_tables = qs.get("include_tables", ["0"])[0] in {"1", "true"}
                    self._send_json(
                        HTTPStatus.OK,
                        get_document_excerpt(doc_id, db_path=db_path, query=q, include_tables=include_tables),
                    )
                elif path == "/api/tasks":
                    st = (qs.get("status", [""])[0] or "").strip() or None
                    limit = int(qs.get("limit", ["50"])[0])
                    self._send_json(HTTPStatus.OK, list_tasks(status=st, limit=limit, db_path=db_path))
                elif path.startswith("/api/tasks/"):
                    task_id = int(path.removeprefix("/api/tasks/"))
                    self._send_json(HTTPStatus.OK, get_task(task_id, db_path=db_path))
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            except (KeyError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            denied = self._post_allowed()
            if denied:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": denied})
                return
            try:
                body = self._read_json_body()
                if path == "/api/computer/notepad-pilot":
                    if safety.is_stopped():
                        raise ValueError("STOP is active")
                    task = create_task(title="Notepad pilot", task_type="computer",
                                       payload={"recipe": "notepad_pilot"}, db_path=db_path)
                    self._send_json(HTTPStatus.CREATED, task)
                elif path == "/api/docs/ingest":
                    root_key = str(body.get("root") or "").strip().lower()
                    relative = str(body.get("relative") or "").strip()
                    if root_key:
                        target = resolve_ingest_path(root_key, relative)
                    else:
                        raw_path = str(body.get("path") or "").strip()
                        if not raw_path:
                            raise ValueError("Choose a file above or enter a folder path inside Desktop or Downloads.")
                        target = Path(raw_path).expanduser()
                        if not target.is_absolute():
                            target = DEFAULT_WORKSPACE_DIR / target
                    self._send_json(
                        HTTPStatus.OK,
                        ingest_path(
                            validate_ingest_path(target),
                            db_path=db_path,
                            recursive=bool(body.get("recursive", not bool(root_key))),
                            force=bool(body.get("force", False)),
                        ),
                    )
                elif path.startswith("/api/docs/") and path.endswith("/analyze"):
                    doc_id = int(path.removeprefix("/api/docs/").removesuffix("/analyze"))
                    self._send_json(
                        HTTPStatus.OK,
                        analyze_document_flash(
                            doc_id,
                            db_path=db_path,
                            force=bool(body.get("force", False)),
                        ),
                    )
                elif path == "/api/safety/stop":
                    self._send_json(HTTPStatus.OK, {"stopped": safety.set_stopped(bool(body.get("on", True)))})
                elif path == "/api/safety/decide":
                    self._send_json(HTTPStatus.OK, safety.decide(int(body.get("id") or 0), bool(body.get("approve")), db_path))
                elif path == "/api/tasks":
                    self._send_json(
                        HTTPStatus.CREATED,
                        create_task(
                            title=str(body.get("title") or ""),
                            task_type=str(body.get("task_type") or "general"),
                            description=str(body.get("description") or ""),
                            status=str(body.get("status") or "queued"),
                            priority=int(body.get("priority") or 5),
                            next_run_at=str(body.get("next_run_at") or ""),
                            db_path=db_path,
                        ),
                    )
                elif path == "/api/tasks/claim":
                    self._send_json(
                        HTTPStatus.OK,
                        claim_next_task(
                            max_concurrent=int(body.get("max_concurrent") or 2),
                            concurrency_group=body.get("concurrency_group"),
                            db_path=db_path,
                        ),
                    )
                elif path.startswith("/api/tasks/") and path.endswith("/status"):
                    task_id = int(path.removeprefix("/api/tasks/").removesuffix("/status"))
                    self._send_json(
                        HTTPStatus.OK,
                        update_task_status(
                            task_id,
                            status=str(body.get("status") or ""),
                            result=body.get("result"),
                            error_text=str(body.get("error_text") or ""),
                            note=str(body.get("note") or ""),
                            db_path=db_path,
                        ),
                    )
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            except (KeyError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    return ThreadingHTTPServer((host, port), WorkforceHandler)


def serve_dashboard(
    host: str = "127.0.0.1",
    port: int = 8765,
    db_path: str | Path | None = None,
    open_browser: bool = False,
) -> None:
    """Run the Mission Control dashboard server until interrupted."""
    server = create_app_server(host=host, port=port, db_path=db_path)
    url = f"http://{host}:{server.server_address[1]}/"
    print(f"Workforce Mission Control running at {url}")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
