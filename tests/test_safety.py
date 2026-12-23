"""Tests for the PC-control safety layer, server.py gating, briefs, backup and dashboard Safety API."""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from workforce import safety
from workforce.backup import backup_db
from workforce.briefs import build_brief
from workforce.dashboard import create_app_server
from workforce.tasks import create_task
from workforce.worker import run_once


class SafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = self.root / "t.db"
        self.stop = self.root / "STOP"
        self._env = mock.patch.dict(os.environ, {
            "WORKFORCE_STOP_FILE": str(self.stop), "WORKFORCE_DB_PATH": str(self.db),
            "WORKFORCE_ALLOWED_ROOTS": str(self.root)})
        self._env.start()
        os.environ.pop("WORKFORCE_CONFIRM", None)

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def test_normal_action_allowed_and_logged(self) -> None:
        self.assertIsNone(safety.gate("type_text", {"text": "hello world"}, db_path=self.db))
        self.assertEqual(safety.recent_actions(5, self.db)[0]["outcome"], "allowed")

    def test_risky_action_needs_one_time_exact_approval(self) -> None:
        args = {"text": "delete all my files"}
        msg = safety.gate("type_text", args, db_path=self.db)
        self.assertIn("BLOCKED", msg)
        pend = safety.pending_approvals(self.db)
        self.assertEqual(len(pend), 1)
        aid = pend[0]["id"]
        # not approved yet -> still blocked (and a fresh approval is requested)
        self.assertIn("BLOCKED", safety.gate("type_text", args, approval_id=aid, db_path=self.db))
        safety.decide(aid, True, self.db)
        # a different action cannot reuse it
        self.assertIn("BLOCKED", safety.gate("type_text", {"text": "send money"}, approval_id=aid, db_path=self.db))
        # exact action works once
        self.assertIsNone(safety.gate("type_text", args, approval_id=aid, db_path=self.db))
        self.assertIn("BLOCKED", safety.gate("type_text", args, approval_id=aid, db_path=self.db))

    def test_denied_and_double_decision(self) -> None:
        safety.gate("press_key", {"key": "delete"}, db_path=self.db)
        aid = safety.pending_approvals(self.db)[0]["id"]
        safety.decide(aid, False, self.db)
        self.assertIn("BLOCKED", safety.gate("press_key", {"key": "delete"}, approval_id=aid, db_path=self.db))
        with self.assertRaises(ValueError):
            safety.decide(aid, True, self.db)
        with self.assertRaises(KeyError):
            safety.decide(9999, True, self.db)

    def test_kill_switch_blocks_everything(self) -> None:
        self.assertTrue(safety.set_stopped(True))
        self.assertIn("kill switch", safety.gate("click", {"x": 1, "y": 1}, db_path=self.db))
        self.assertFalse(safety.set_stopped(False))
        self.assertIsNone(safety.gate("click", {"x": 1, "y": 1}, db_path=self.db))

    def test_rate_limit_and_strict_mode_and_url(self) -> None:
        with mock.patch.object(safety, "MAX_ACTIONS_PER_MIN", 3):
            for _ in range(3):
                self.assertIsNone(safety.gate("scroll", {"d": 1}, db_path=self.db))
            self.assertIn("actions in a minute", safety.gate("scroll", {"d": 1}, db_path=self.db))
        self.assertIn("BLOCKED", safety.gate("open_browser", {"url": "https://mybank.com/login"}, db_path=self.db))
        self.assertIsNone(safety.gate("open_browser", {"url": "https://example.org/"}, db_path=self.db))
        with mock.patch.dict(os.environ, {"WORKFORCE_CONFIRM": "all"}):
            self.assertIn("BLOCKED", safety.gate("click", {"x": 5, "y": 5}, db_path=self.db))

    def test_server_py_tools_are_gated(self) -> None:
        calls = []
        pag = types.SimpleNamespace(FAILSAFE=True, PAUSE=0, click=lambda *a: calls.append(("click", a)),
                                    write=lambda *a, **k: calls.append(("write", a)), press=lambda k: calls.append(("press", k)),
                                    hotkey=lambda *k: None, scroll=lambda n: None)
        class FakeMCP:
            def __init__(self, *_): pass
            def tool(self): return lambda f: f
            def run(self, **_): pass
        stubs = {
            "pyautogui": pag,
            "mss": types.SimpleNamespace(mss=lambda: mock.MagicMock()),
            "PIL": types.SimpleNamespace(Image=types.SimpleNamespace()),
            "PIL.Image": types.SimpleNamespace(),
            "mcp": types.ModuleType("mcp"), "mcp.server": types.ModuleType("mcp.server"),
            "mcp.server.fastmcp": types.SimpleNamespace(FastMCP=FakeMCP, Image=object),
        }
        sys.modules.pop("server", None)
        with mock.patch.dict(sys.modules, stubs):
            root = str(Path(__file__).resolve().parent.parent)
            sys.path.insert(0, root)
            try:
                srv = importlib.import_module("server")
            finally:
                sys.path.remove(root)
            with mock.patch.object(srv.mss, "mss") as m:
                m.return_value.__enter__.return_value.monitors = [None, {"width": 1920, "height": 1080}]
                self.assertIn("Clicked", srv.click(10, 10))
            self.assertIn("BLOCKED", srv.type_text("please delete everything"))
            self.assertIn("Text typed", srv.type_text("hello"))
            safety.set_stopped(True)
            with mock.patch.object(srv.mss, "mss") as m:
                m.return_value.__enter__.return_value.monitors = [None, {"width": 1920, "height": 1080}]
                self.assertIn("kill switch", srv.click(10, 10))
            self.assertIn("kill switch", srv.press_key("enter"))
        sys.modules.pop("server", None)
        self.assertEqual([c[0] for c in calls], ["click", "write"])

    def test_dashboard_safety_api(self) -> None:
        server = create_app_server(host="127.0.0.1", port=0, db_path=self.db)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def req(method, path, body=None, token=""):
                data = json.dumps(body).encode() if body is not None else None
                h = {"Content-Type": "application/json", "X-Workforce-Token": token} if data is not None else {}
                with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=h, method=method), timeout=5) as r:
                    return r.read().decode()
            token = re.search(r'name="wf-token" content="([^"]+)"', req("GET", "/")).group(1)
            self.assertFalse(json.loads(req("GET", "/api/safety"))["stopped"])
            with self.assertRaises(urllib.error.HTTPError):
                req("POST", "/api/safety/stop", {"on": True}, token="bad")
            self.assertTrue(json.loads(req("POST", "/api/safety/stop", {"on": True}, token))["stopped"])
            self.assertTrue(self.stop.exists())
            self.assertFalse(json.loads(req("POST", "/api/safety/stop", {"on": False}, token))["stopped"])
            safety.gate("type_text", {"text": "buy it"}, db_path=self.db)
            d = json.loads(req("GET", "/api/safety"))
            self.assertEqual(len(d["pending"]), 1)
            res = json.loads(req("POST", "/api/safety/decide", {"id": d["pending"][0]["id"], "approve": True}, token))
            self.assertEqual(res["status"], "approved")
        finally:
            server.shutdown()
            server.server_close()

    def test_backup_keeps_newest(self) -> None:
        create_task("x", db_path=self.db)
        out = None
        for i in range(4):
            with mock.patch("workforce.backup.datetime") as dt:
                dt.now.return_value.strftime.return_value = f"20260101-00000{i}"
                out = backup_db(self.db, keep=2)
        self.assertTrue(out["backed_up"])
        self.assertEqual(len(list((self.root / "backups").glob("*.db"))), 2)
        self.assertFalse(backup_db(self.root / "missing.db")["backed_up"])

    def test_briefs_and_strict_json_worker(self) -> None:
        prompt, check = build_brief({"goal": "Rate it", "json_keys": ["score", "why"]})
        self.assertIn("exactly these keys: score, why", prompt)
        self.assertTrue(check('{"score": 5, "why": "ok"}'))
        self.assertTrue(check('```json\n{"score": 5, "why": "ok"}\n```'))
        self.assertFalse(check('{"score": 5}'))
        self.assertFalse(check("not json"))
        with self.assertRaises(ValueError):
            build_brief({})
        # worker retries on the escalation tier when the local answer is not valid JSON
        replies = iter([("nope", 3, 0), ('{"score": 1, "why": "x"}', 4, 4)])
        tiers = [{"provider": "ollama", "model": "m", "call": lambda p, m: next(replies)},
                 {"provider": "gemini", "model": "f", "call": lambda p, m: next(replies)}]
        create_task("J", payload={"goal": "Rate it", "json_keys": ["score", "why"]}, db_path=self.db)
        out = run_once(db_path=self.db, tiers=tiers)
        self.assertEqual(out["task"]["status"], "completed")
        self.assertEqual(out["task"]["result"]["provider"], "gemini")


if __name__ == "__main__":
    unittest.main()
