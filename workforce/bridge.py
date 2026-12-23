"""Universal Eyes+Hands bridge: a tiny local HTTP API that ANY AI tool can use.

MCP clients (Claude Desktop, Cursor, Antigravity, LM Studio...) use server.py / workforce_mcp.py.
Everything else - Open WebUI tools, a Python script, n8n, a local LLM agent, a browser extension -
can use this plain HTTP API instead. Every action still goes through the same safety gate.

    GET  /                      help text (paste into any AI as its instructions)
    GET  /openapi.json          OpenAPI schema (for tools that import "actions")
    GET  /screen                screen size
    GET  /screenshot            PNG  (?max=1280 to downscale, ?b64=1 for JSON base64)
    POST /act                   {"action":"click","x":..,"y":..}  (same actions as the computer agent)
    POST /goal                  {"goal":"...","max_steps":25} -> queues a 'computer' task for the local agent
    GET  /task/<id>             task status/result
    GET  /status                kill switch, pending approvals, local AI services

Auth: header  X-Token: <token>  (or ?token=...). Token lives in data/bridge_token.txt.
Only listens on 127.0.0.1 by default.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from workforce import DEFAULT_DATA_DIR

PORT = int(os.environ.get("WORKFORCE_BRIDGE_PORT", "8770"))
TOKEN_FILE = DEFAULT_DATA_DIR / "bridge_token.txt"


def get_token() -> str:
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_urlsafe(24), encoding="utf-8")
    return TOKEN_FILE.read_text(encoding="utf-8").strip()


HELP = """You can SEE and CONTROL this Windows PC through a local HTTP API at http://127.0.0.1:{port}
Send header X-Token: {token}

1. GET /screenshot?max=1280&b64=1  -> {{"png_base64":..., "width":..., "height":..., "scale":...}}
   Look at it. Coordinates you send must be in THIS image's pixels (the bridge rescales for you
   when you pass the same "scale" back).
2. POST /act with ONE action JSON, e.g.
   {{"action":"click","x":640,"y":400,"scale":1.5}}
   {{"action":"type","text":"hello"}}   {{"action":"key","key":"enter"}}
   {{"action":"scroll","direction":"down","amount":3}}   {{"action":"open_url","url":"https://..."}}
   {{"action":"double_click"|"right_click", "x":..,"y":..}}   {{"action":"wait","seconds":2}}
3. Take a new screenshot to check the result. Repeat. One action at a time.

Or hand over a whole goal: POST /goal {{"goal":"open notepad and type hi"}} and poll GET /task/<id>.

Safety: risky actions (typing words like delete/pay/password, banking/login URLs, delete/win keys)
come back BLOCKED with an approval number. Tell the user to press Approve in Mission Control
(http://127.0.0.1:8765, Safety tab), then repeat the same call with "approval_id": N.
If the kill switch is on, everything is blocked. Never type passwords or payment details.
"""


def openapi(port: int) -> dict[str, Any]:
    act_schema = {"type": "object", "required": ["action"], "properties": {
        "action": {"type": "string", "enum": ["click", "double_click", "right_click", "type", "key", "scroll", "open_url", "wait"]},
        "x": {"type": "integer"}, "y": {"type": "integer"}, "scale": {"type": "number"},
        "text": {"type": "string"}, "key": {"type": "string"}, "direction": {"type": "string", "enum": ["up", "down"]},
        "amount": {"type": "integer"}, "url": {"type": "string"}, "seconds": {"type": "number"},
        "approval_id": {"type": "integer"}}}
    return {
        "openapi": "3.1.0", "info": {"title": "Workforce Eyes+Hands", "version": "1.0"},
        "servers": [{"url": f"http://127.0.0.1:{port}"}],
        "components": {"securitySchemes": {"token": {"type": "apiKey", "in": "header", "name": "X-Token"}}},
        "security": [{"token": []}],
        "paths": {
            "/screenshot": {"get": {"operationId": "screenshot", "summary": "See the screen (PNG as base64)",
                                    "parameters": [{"name": "b64", "in": "query", "schema": {"type": "integer", "default": 1}},
                                                   {"name": "max", "in": "query", "schema": {"type": "integer", "default": 1280}}],
                                    "responses": {"200": {"description": "image"}}}},
            "/act": {"post": {"operationId": "act", "summary": "Do ONE mouse/keyboard action",
                              "requestBody": {"content": {"application/json": {"schema": act_schema}}},
                              "responses": {"200": {"description": "result"}}}},
            "/goal": {"post": {"operationId": "goal", "summary": "Give the local agent a whole goal",
                               "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {
                                   "goal": {"type": "string"}, "max_steps": {"type": "integer"}}}}}},
                               "responses": {"200": {"description": "task"}}}},
            "/task/{id}": {"get": {"operationId": "task", "summary": "Task status",
                                   "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                                   "responses": {"200": {"description": "task"}}}},
            "/status": {"get": {"operationId": "status", "summary": "Kill switch, approvals, local AI",
                                "responses": {"200": {"description": "status"}}}},
        }}


def make_handler(token: str, port: int):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def _send(self, code: int, body: Any, ctype: str = "application/json") -> None:
            data = body if isinstance(body, bytes) else (body.encode() if isinstance(body, str) else json.dumps(body).encode())
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1")
            self.end_headers()
            self.wfile.write(data)

        def _authed(self, q: dict) -> bool:
            given = self.headers.get("X-Token") or (q.get("token") or [""])[0]
            return secrets.compare_digest(given, token)

        def _body(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100_000:
                raise ValueError("body too large")
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self) -> None:
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/":
                return self._send(200, HELP.format(port=port, token="<your token from data/bridge_token.txt>"), "text/plain; charset=utf-8")
            if u.path == "/openapi.json":
                return self._send(200, openapi(port))
            if not self._authed(q):
                return self._send(401, {"error": "missing or wrong X-Token"})
            try:
                if u.path == "/screen":
                    from workforce.hands import screen_size
                    return self._send(200, screen_size())
                if u.path == "/screenshot":
                    from PIL import Image
                    import io
                    from workforce.hands import screenshot_png
                    png, scale = screenshot_png(int((q.get("max") or ["1280"])[0]))
                    if (q.get("b64") or ["0"])[0] == "1":
                        w, h = Image.open(io.BytesIO(png)).size
                        return self._send(200, {"png_base64": base64.b64encode(png).decode(), "width": w, "height": h, "scale": scale})
                    return self._send(200, png, "image/png")
                if u.path == "/status":
                    from workforce.local_ai import status as ai_status
                    from workforce.safety import is_stopped, pending_approvals
                    return self._send(200, {"kill_switch": is_stopped(), "pending_approvals": pending_approvals(), "local_ai": ai_status()})
                if u.path.startswith("/task/"):
                    from workforce.tasks import get_task
                    return self._send(200, get_task(int(u.path.removeprefix("/task/"))))
                return self._send(404, {"error": "not found"})
            except Exception as exc:
                return self._send(500, {"error": str(exc)})

        def do_POST(self) -> None:
            u = urlparse(self.path)
            if not self._authed(parse_qs(u.query)):
                return self._send(401, {"error": "missing or wrong X-Token"})
            try:
                body = self._body()
                if u.path == "/act":
                    from workforce.hands import act
                    scale = float(body.pop("scale", 1.0) or 1.0)
                    aid = int(body.pop("approval_id", 0) or 0)
                    return self._send(200, act(body, approval_id=aid, scale=scale))
                if u.path == "/goal":
                    from workforce.tasks import create_task
                    goal = str(body.get("goal", "")).strip()
                    if not goal:
                        return self._send(400, {"error": "goal is required"})
                    t = create_task(title=goal[:80], task_type="computer", description=goal,
                                    payload={"goal": goal, "max_steps": int(body.get("max_steps", 25))})
                    return self._send(200, {"task_id": t["id"], "code": t.get("code"), "note": "the worker must be running"})
                return self._send(404, {"error": "not found"})
            except Exception as exc:
                return self._send(500, {"error": str(exc)})
    return H


def serve(host: str = "127.0.0.1", port: int = PORT) -> None:
    token = get_token()
    srv = ThreadingHTTPServer((host, port), make_handler(token, port))
    print(f"Eyes+Hands bridge on http://{host}:{port}  (token in {TOKEN_FILE})")
    print(f"Instructions for any AI: http://{host}:{port}/   OpenAPI: http://{host}:{port}/openapi.json")
    srv.serve_forever()
