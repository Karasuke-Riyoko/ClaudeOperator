from __future__ import annotations

import io
import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from PIL import Image

from workforce import computer_agent, safety, vision
from workforce.dashboard import create_app_server
from workforce.tasks import create_task
from workforce.worker import run_once


class ComputerReliabilityTests(unittest.TestCase):
    def test_strict_mode_checks_scroll(self):
        with mock.patch.dict("os.environ", {"WORKFORCE_CONFIRM": "all"}):
            self.assertIn("strict mode", safety.risk_reason("scroll", {}))

    def test_vision_cloud_requires_explicit_opt_in(self):
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "fake", "WORKFORCE_ALLOW_CLOUD_VISION": ""}):
            self.assertEqual([tier["provider"] for tier in vision.tiers()], ["ollama"])
        with mock.patch.dict("os.environ", {"WORKFORCE_ALLOW_CLOUD_VISION": "1"}):
            self.assertEqual([tier["provider"] for tier in vision.tiers()], ["ollama", "gemini"])

    def test_computer_task_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "workforce.db"
            create_task("Test task", task_type="computer", db_path=db)
            handler = mock.Mock(side_effect=RuntimeError("input failed"))
            result = run_once(db_path=db, max_retries=2, handlers={"computer": handler})
            handler.assert_called_once()
            self.assertEqual(result["task"]["status"], "failed")

    def test_late_model_response_does_not_execute_input(self):
        def late_action(*args, **kwargs):
            tick[0] = 2.0
            return {"action": "type", "text": "hi", "_provider": "ollama", "_model": "mock"}

        tick = [0.0]
        with tempfile.TemporaryDirectory() as directory:
            png = io.BytesIO()
            Image.new("RGB", (8, 8)).save(png, format="PNG")
            with (mock.patch.object(computer_agent, "RUNS_DIR", Path(directory)),
                  mock.patch.object(computer_agent, "is_stopped", return_value=False),
                  mock.patch.object(computer_agent, "_foreground_window", return_value=1),
                  mock.patch.object(computer_agent.time, "monotonic", side_effect=lambda: tick[0]),
                  mock.patch.object(computer_agent, "screenshot_png", return_value=(png.getvalue(), 1.0)),
                  mock.patch.object(vision, "next_action", side_effect=late_action),
                  mock.patch.object(computer_agent, "act") as act):
                result = computer_agent.run_goal("Type hi", deadline=1.0)
            act.assert_not_called()
            self.assertEqual(result["status"], "stopped")
            self.assertIn("deadline", result["result"])

    def test_approval_with_changed_focus_does_not_replay_input(self):
        with tempfile.TemporaryDirectory() as directory:
            png = io.BytesIO()
            Image.new("RGB", (8, 8)).save(png, format="PNG")
            proposed = {"action": "type", "text": "hi", "_provider": "ollama", "_model": "mock"}
            with (mock.patch.object(computer_agent, "RUNS_DIR", Path(directory)),
                  mock.patch.object(computer_agent, "is_stopped", return_value=False),
                  mock.patch.object(computer_agent, "_foreground_window", side_effect=[1, 1, 2]),
                  mock.patch.object(computer_agent, "screenshot_png", return_value=(png.getvalue(), 1.0)),
                  mock.patch.object(vision, "next_action", return_value=proposed),
                  mock.patch.object(computer_agent, "_approval_status", return_value="approved"),
                  mock.patch.object(computer_agent, "act", return_value={"ok": False, "approval_id": 1}) as act):
                result = computer_agent.run_goal("Type hi")
            act.assert_called_once()
            self.assertEqual(result["status"], "stopped")
            self.assertIn("desktop changed", result["result"])

    def test_run_http_api_lists_steps_and_protects_screenshots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runs = root / "runs"
            run = runs / "recorded-run"
            run.mkdir(parents=True)
            png = io.BytesIO()
            Image.new("RGB", (8, 8)).save(png, format="PNG")
            (run / "step_01.png").write_bytes(png.getvalue())
            (run / "run.json").write_text(json.dumps({
                "run_id": run.name, "status": "completed", "goal": "Type hi",
                "steps": [{"step": 1, "screenshot": "step_01.png", "action": {"action": "type"}}],
            }), encoding="utf-8")
            with mock.patch.object(computer_agent, "RUNS_DIR", runs):
                server = create_app_server(port=0, db_path=root / "workforce.db")
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base = f"http://127.0.0.1:{server.server_port}"
                try:
                    with urllib.request.urlopen(base + "/", timeout=5) as response:
                        markup = response.read().decode()
                    self.assertIn('data-tab="computer"', markup)
                    token = re.search(r'name="wf-token" content="([^"]+)"', markup)[1]

                    def get(path, token=""):
                        request = urllib.request.Request(base + path, headers={"X-Workforce-Token": token})
                        with urllib.request.urlopen(request, timeout=5) as response:
                            return response.read()

                    path = "/api/runs/" + run.name
                    with self.assertRaises(urllib.error.HTTPError) as denied:
                        get(path + "/step_01.png")
                    self.assertEqual(denied.exception.code, 403)
                    denied.exception.close()
                    self.assertEqual(json.loads(get("/api/runs", token))[0]["steps"], 1)
                    self.assertEqual(json.loads(get(path, token))["status"], "completed")
                    self.assertEqual(get(path + "/step_01.png", token), png.getvalue())
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join()
