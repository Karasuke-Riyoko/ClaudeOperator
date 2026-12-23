"""Tests for Phase 4 document extraction/FTS5 and Phase 5 SQLite task queue."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pymupdf
from docx import Document

import workforce_mcp
from workforce.cli import main as cli_main
from workforce.dashboard import create_app_server
from workforce.index import (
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


def _create_sample_pdf(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Quarterly Quantum Widget Report\nRevenue rose 42 percent in Q3.")
    doc.set_metadata({"title": "Q3 Widget PDF", "author": "Operations"})
    doc.save(str(path))
    doc.close()


def _create_sample_docx(path: Path) -> None:
    doc = Document()
    doc.core_properties.title = "Vendor Policy DOCX"
    doc.core_properties.author = "Legal Team"
    doc.add_heading("Procurement Guidelines", level=1)
    doc.add_paragraph("Always verify invoice totals before payment.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Tier"
    table.cell(0, 1).text = "Limit"
    table.cell(1, 0).text = "Standard"
    table.cell(1, 1).text = "5000"
    doc.save(str(path))


class WorkforcePipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "test_workforce.db"
        self.docs_dir = self.root / "incoming"
        self.docs_dir.mkdir(parents=True, exist_ok=True)
        self._env = mock.patch.dict(os.environ, {"WORKFORCE_ALLOWED_ROOTS": str(self.root)}, clear=False)
        self._env.start()

        _create_sample_pdf(self.docs_dir / "report.pdf")
        _create_sample_docx(self.docs_dir / "policy.docx")
        (self.docs_dir / "notes.txt").write_text("# Field Notes\nLocal caching saves tokens.", encoding="utf-8")
        (self.docs_dir / "page.html").write_text(
            "<html><head><title>Status Page</title><script>ignoreMe()</script></head>"
            "<body><h1>System OK</h1><table><tr><th>Service</th><th>State</th></tr>"
            "<tr><td>Indexer</td><td>Healthy</td></tr></table></body></html>",
            encoding="utf-8",
        )
        (self.docs_dir / "metrics.csv").write_text("metric,value\nlatency_ms,18\naccuracy,0.99\n", encoding="utf-8")
        # Duplicate byte-for-byte copy of notes.txt to verify SHA-256 deduplication.
        (self.docs_dir / "notes_copy.txt").write_text("# Field Notes\nLocal caching saves tokens.", encoding="utf-8")

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def test_phase4_ingest_cache_dedup_search_and_excerpt(self) -> None:
        first = ingest_path(self.docs_dir, db_path=self.db_path)
        self.assertEqual(first["indexed"], 5)
        self.assertEqual(first["deduplicated"], 1)
        self.assertEqual(first["errors"], [])

        second = ingest_path(self.docs_dir, db_path=self.db_path)
        self.assertEqual(second["indexed"], 0)
        self.assertEqual(second["cached"], 6)

        stats = get_document_stats(db_path=self.db_path)
        self.assertEqual(stats["unique_documents"], 5)
        self.assertEqual(stats["deduplicated_aliases"], 1)

        pdf_hits = search_documents("Quantum Widget", db_path=self.db_path)
        self.assertEqual(len(pdf_hits), 1)
        self.assertEqual(pdf_hits[0]["doc_type"], "pdf")
        self.assertEqual(pdf_hits[0]["title"], "Q3 Widget PDF")

        docx_hits = search_documents("Procurement", doc_type="docx", db_path=self.db_path)
        self.assertEqual(len(docx_hits), 1)
        excerpt = get_document_excerpt(docx_hits[0]["id"], include_tables=True, db_path=self.db_path)
        self.assertIn("invoice totals", excerpt["excerpt"])
        self.assertEqual(excerpt["tables_preview"][0][1], ["Standard", "5000"])

        html_hits = search_documents("Indexer Healthy", doc_type="html", db_path=self.db_path)
        self.assertEqual(len(html_hits), 1)
        html_excerpt = get_document_excerpt(html_hits[0]["id"], db_path=self.db_path)
        self.assertNotIn("ignoreMe", html_excerpt["excerpt"])

        csv_hits = search_documents("latency_ms", doc_type="csv", db_path=self.db_path)
        self.assertEqual(len(csv_hits), 1)

        # Punctuation safety in FTS5 fallback
        punct_hits = search_documents("C++ / Q3-Widget!", db_path=self.db_path)
        self.assertIsInstance(punct_hits, list)

    def test_phase4_flash_skip_without_key(self) -> None:
        ingest_path(self.docs_dir / "notes.txt", db_path=self.db_path)
        hits = search_documents("caching", db_path=self.db_path)
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}, clear=False):
            res = analyze_document_flash(hits[0]["id"], db_path=self.db_path)
        self.assertEqual(res["status"], "skipped")

    def test_phase4_alias_preserved_when_canonical_updated(self) -> None:
        first = ingest_path(self.docs_dir, db_path=self.db_path)
        self.assertEqual(first["deduplicated"], 1)
        (self.docs_dir / "notes.txt").write_text("# Updated Notes\nBrand new alpha keyword.", encoding="utf-8")
        second = ingest_path(self.docs_dir, db_path=self.db_path)
        self.assertEqual(second["updated"], 1)

        old_hits = search_documents("Local caching saves tokens", db_path=self.db_path)
        new_hits = search_documents("alpha keyword", db_path=self.db_path)
        self.assertEqual(len(old_hits), 1)
        self.assertEqual(old_hits[0]["file_name"], "notes_copy.txt")
        self.assertEqual(len(new_hits), 1)
        self.assertEqual(new_hits[0]["file_name"], "notes.txt")

    def test_phase4_query_centered_excerpt_and_cli(self) -> None:
        long_file = self.docs_dir / "long.txt"
        long_file.write_text(("intro padding. " * 120) + "NEEDLE_TOKEN appears right here." + (" tail padding." * 80), encoding="utf-8")
        # Virtualenv/hidden directories should be ignored during recursive ingestion.
        venv_dir = self.docs_dir / ".venv" / "Lib"
        venv_dir.mkdir(parents=True, exist_ok=True)
        (venv_dir / "ignored.txt").write_text("should never be indexed", encoding="utf-8")

        summary = ingest_path(self.docs_dir, db_path=self.db_path)
        self.assertEqual(summary["indexed"], 6)
        self.assertEqual(search_documents("never be indexed", db_path=self.db_path), [])

        hits = search_documents("NEEDLE_TOKEN", db_path=self.db_path)
        excerpt = get_document_excerpt(hits[0]["id"], query="NEEDLE_TOKEN", max_chars=250, db_path=self.db_path)
        self.assertIn("NEEDLE_TOKEN", excerpt["excerpt"])

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cli_main(["--db", str(self.db_path), "docs", "stats"]), 0)
            self.assertEqual(cli_main(["--db", str(self.db_path), "tasks", "add", "CLI Task", "--priority", "1"]), 0)
            self.assertEqual(cli_main(["--db", str(self.db_path), "tasks", "claim", "--max-concurrent", "2"]), 0)
        self.assertIn("CLI Task", buf.getvalue())

    def test_phase4_flash_mocked_and_cached(self) -> None:
        ingest_path(self.docs_dir, db_path=self.db_path)
        hits = search_documents("Local caching saves tokens", db_path=self.db_path)
        doc_id = hits[0]["id"]

        fake_output = json.dumps({
            "document_kind": "notes",
            "summary": "Field notes highlighting local caching for token savings.",
            "key_findings": ["Local caching saves tokens"],
            "entities": ["SQLite"],
            "needs_deep_reasoning": False,
            "reasoning_reason": "Simple factual note.",
        })
        fake_client = mock.MagicMock()
        fake_client.interactions.create.return_value = SimpleNamespace(output_text=fake_output)

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-only-placeholder"}, clear=False):
            with mock.patch("google.genai.Client", return_value=fake_client):
                first = analyze_document_flash(doc_id, db_path=self.db_path)
                second = analyze_document_flash(doc_id, db_path=self.db_path)

        self.assertEqual(first["status"], "analyzed")
        self.assertEqual(second["status"], "cached")
        fake_client.interactions.create.assert_called_once()

    def test_mcp_tool_wrappers(self) -> None:
        with mock.patch.dict(os.environ, {"WORKFORCE_DB_PATH": str(self.db_path)}, clear=False):
            ingest_res = workforce_mcp.ingest_documents(str(self.docs_dir))
            self.assertEqual(ingest_res["indexed"], 5)
            hits = workforce_mcp.search_documents_fts("Quantum Widget")
            self.assertEqual(len(hits), 1)
            excerpt = workforce_mcp.get_document_excerpt_tool(hits[0]["id"], max_chars=500)
            self.assertIn("Quantum Widget", excerpt["excerpt"])
            stats = workforce_mcp.get_index_stats()
            self.assertEqual(stats["unique_documents"], 5)

            task = workforce_mcp.create_workforce_task("MCP Task", task_type="research", priority=1)
            claimed = workforce_mcp.claim_next_workforce_task(max_concurrent=1)
            self.assertTrue(claimed["claimed"])
            self.assertEqual(claimed["task"]["id"], task["id"])
            updated = workforce_mcp.update_workforce_task(task["id"], "completed", result_json='{"ok": true}')
            self.assertEqual(updated["status"], "completed")

    def test_mission_control_dashboard_http_api(self) -> None:
        server = create_app_server(host="127.0.0.1", port=0, db_path=self.db_path)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            token_holder = {"t": ""}

            def _req(method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, str]:
                data = json.dumps(body).encode("utf-8") if body is not None else None
                headers = {}
                if data is not None:
                    headers["Content-Type"] = "application/json"
                    headers["X-Workforce-Token"] = token_holder["t"] if token is None else token
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, resp.read().decode("utf-8")

            status_code, html = _req("GET", "/")
            self.assertEqual(status_code, 200)
            self.assertIn("Mission Control", html)
            import re as _re
            match = _re.search(r'name="wf-token" content="([^"]+)"', html)
            self.assertIsNotNone(match)
            token_holder["t"] = match.group(1)

            # POST without the token must be rejected (CSRF guard).
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                _req("POST", "/api/tasks", {"title": "x"}, token="wrong")
            self.assertEqual(ctx.exception.code, 403)
            # Ingest outside the allowlist must be rejected.
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                _req("POST", "/api/docs/ingest", {"path": "/etc"})
            self.assertEqual(ctx2.exception.code, 400)

            _, ingest_raw = _req("POST", "/api/docs/ingest", {"path": str(self.docs_dir)})
            self.assertEqual(json.loads(ingest_raw)["indexed"], 5)

            _, search_raw = _req("GET", "/api/docs/search?q=Quantum")
            hits = json.loads(search_raw)
            self.assertEqual(len(hits), 1)

            _, doc_raw = _req("GET", f"/api/docs/{hits[0]['id']}?include_tables=1")
            self.assertIn("Quantum Widget", json.loads(doc_raw)["excerpt"])

            code, task_raw = _req("POST", "/api/tasks", {"title": "Dashboard Task", "priority": 1})
            self.assertEqual(code, 201)
            task = json.loads(task_raw)

            _, claim_raw = _req("POST", "/api/tasks/claim", {"max_concurrent": 2})
            self.assertTrue(json.loads(claim_raw)["claimed"])

            _, done_raw = _req("POST", f"/api/tasks/{task['id']}/status", {"status": "completed"})
            self.assertEqual(json.loads(done_raw)["status"], "completed")

            _, sys_raw = _req("GET", "/api/status")
            sys_status = json.loads(sys_raw)
            self.assertEqual(sys_status["documents"]["unique_documents"], 5)
            self.assertEqual(sys_status["tasks"]["counts"]["completed"], 1)
            self.assertGreaterEqual(len(sys_status["agents"]), 1)

            _, agents_raw = _req("GET", "/api/agents")
            agents = json.loads(agents_raw)
            self.assertTrue(any(a["id"] == "claude-code" for a in agents))
            mcp_agents = workforce_mcp.list_device_agents(include_versions=False)
            # Discovery is host-dependent (CI/Linux has no Antigravity); assert shape, not installs.
            self.assertTrue(all("id" in a and "status" in a for a in mcp_agents))
            self.assertEqual({a["id"] for a in mcp_agents}, {a["id"] for a in agents})
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def _recover_with_cutoff(self, task_id: int) -> list[int]:
        # Backdate updated_at so the task looks stale, then recover.
        from workforce.db import connect
        with connect(self.db_path) as conn:
            conn.execute("UPDATE tasks SET updated_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (task_id,))
            conn.commit()
        from workforce.tasks import recover_stale_tasks
        ids = recover_stale_tasks(stale_minutes=5, db_path=self.db_path)
        self.assertEqual(get_task(task_id, db_path=self.db_path)["status"], "queued")
        return ids

    def test_hardening_task_logic(self) -> None:
        from workforce.tasks import recover_stale_tasks, run_doc_batch_task
        from workforce import validate_ingest_path

        # doc_batch reports ingested document ids (previously read a missing key -> 0 docs).
        done = run_doc_batch_task(str(self.docs_dir), db_path=self.db_path)
        self.assertEqual(done["status"], "completed")
        self.assertGreaterEqual(done["result"]["document_count"], 5)

        # Cap is honoured: with the cap at 1 and one task running, a batch is queued, not run.
        busy = create_task("Busy", db_path=self.db_path)
        claim_next_task(max_concurrent=1, db_path=self.db_path)
        queued = run_doc_batch_task(str(self.docs_dir), max_concurrent=1, db_path=self.db_path)
        self.assertEqual(queued["status"], "queued")
        update_task_status(busy["id"], "cancelled", db_path=self.db_path)

        # Terminal tasks cannot jump to another terminal state.
        t2 = create_task("Done", db_path=self.db_path)
        claim_next_task(max_concurrent=5, db_path=self.db_path)
        update_task_status(t2["id"], "completed", db_path=self.db_path)
        with self.assertRaises(ValueError):
            update_task_status(t2["id"], "failed", db_path=self.db_path)

        # Bad timestamps are rejected; offsets are normalized to UTC.
        with self.assertRaises(ValueError):
            create_task("Bad", status="scheduled", next_run_at="tomorrow", db_path=self.db_path)
        ok = create_task("Tz", status="scheduled", next_run_at="2099-01-01T05:30:00+05:30", db_path=self.db_path)
        self.assertEqual(ok["next_run_at"], "2099-01-01T00:00:00+00:00")

        # Path allowlist.
        with self.assertRaises(ValueError):
            validate_ingest_path("/etc")
        self.assertEqual(validate_ingest_path(self.docs_dir), self.docs_dir.resolve())

        # Stale running tasks are re-queued.
        t3 = create_task("Stale", db_path=self.db_path)
        claim_next_task(max_concurrent=5, db_path=self.db_path)
        self.assertIn(t3["id"], self._recover_with_cutoff(t3["id"]))

    def test_worker_router_and_budget(self) -> None:
        from workforce.worker import run_once
        from workforce.usage import usage_summary, BudgetExceeded, check_budget

        calls = []
        def bad_local(prompt, model):
            calls.append("local"); return ("", 5, 0)          # fails the check -> escalate
        def good_cloud(prompt, model):
            calls.append("cloud"); return ("hello", 10, 4)
        tiers = [{"provider": "ollama", "model": "m", "call": bad_local},
                 {"provider": "gemini", "model": "f", "call": good_cloud}]

        create_task("Ask", payload={"prompt": "say hi"}, db_path=self.db_path)
        out = run_once(db_path=self.db_path, tiers=tiers)
        self.assertEqual(out["task"]["status"], "completed")
        self.assertEqual(out["task"]["result"]["provider"], "gemini")
        self.assertEqual(calls, ["local", "cloud"])
        u = usage_summary(self.db_path)
        self.assertEqual(u["cloud_tokens_today"], 14)  # local tokens are free and not counted

        # Cap reached -> cloud skipped; with local failing too, the task fails cleanly.
        with mock.patch.dict(os.environ, {"WORKFORCE_DAILY_TOKEN_CAP": "10"}):
            with self.assertRaises(BudgetExceeded):
                check_budget("gemini", self.db_path)
            create_task("Ask2", payload={"prompt": "again"}, db_path=self.db_path)
            out2 = run_once(db_path=self.db_path, tiers=tiers, max_retries=0)
            self.assertEqual(out2["task"]["status"], "failed")

        # Step limit stops runaway handlers; unknown types fail without crashing.
        def loopy(ctx):
            while True:
                ctx.ask("again")
        create_task("Loop", task_type="research", db_path=self.db_path)
        out3 = run_once(db_path=self.db_path, handlers={"research": loopy}, tiers=[{"provider": "ollama", "model": "m", "call": lambda p, m: ("x", 1, 1)}], max_steps=3)
        self.assertEqual(out3["task"]["status"], "failed")
        self.assertIn("max_steps", out3["task"]["error_text"])
        create_task("Odd", task_type="monitor", db_path=self.db_path)
        self.assertEqual(run_once(db_path=self.db_path, handlers={})["task"]["status"], "failed")

    def test_router_picks_model_by_task_type(self) -> None:
        from workforce.router import local_model_for, default_tiers
        self.assertEqual(local_model_for("code_review"), "coding-7b-qwen2.5-coder")
        self.assertEqual(local_model_for("monitor"), "fast-3b-llama3.2")
        self.assertEqual(local_model_for(None), "general-7b-qwen2.5")
        with mock.patch.dict(os.environ, {"WORKFORCE_MODEL_RESEARCH": "phi4-mini:latest"}):
            self.assertEqual(default_tiers("research")[0]["model"], "phi4-mini:latest")
        self.assertEqual(default_tiers("research")[1]["provider"], "gemini")

    def test_phase5_task_queue_and_concurrency_cap(self) -> None:
        t1 = create_task("Research a technology", task_type="research", priority=2, db_path=self.db_path)
        t2 = create_task("Read 30 PDFs", task_type="doc_batch", priority=1, db_path=self.db_path)
        t3 = create_task("Review project source code", task_type="code_review", priority=3, db_path=self.db_path)
        t4 = create_task(
            "Monitor a website",
            task_type="monitor",
            status="scheduled",
            schedule_expr="0 * * * *",
            next_run_at="2099-01-01T00:00:00+00:00",
            db_path=self.db_path,
        )
        self.assertEqual(t1["code"], "TASK-001")
        self.assertEqual(t4["status"], "scheduled")

        # Claim up to max_concurrent=2; highest priority (t2) runs first, then t1.
        c1 = claim_next_task(max_concurrent=2, db_path=self.db_path)
        c2 = claim_next_task(max_concurrent=2, db_path=self.db_path)
        c3 = claim_next_task(max_concurrent=2, db_path=self.db_path)
        self.assertTrue(c1["claimed"])
        self.assertEqual(c1["task"]["id"], t2["id"])
        self.assertTrue(c2["claimed"])
        self.assertEqual(c2["task"]["id"], t1["id"])
        self.assertFalse(c3["claimed"])
        self.assertIn("Concurrency limit reached", c3["reason"])

        # Complete t2 so slot opens and t3 can be claimed.
        done = update_task_status(t2["id"], status="completed", result={"pdfs": 30}, db_path=self.db_path)
        self.assertEqual(done["status"], "completed")
        c4 = claim_next_task(max_concurrent=2, db_path=self.db_path)
        self.assertTrue(c4["claimed"])
        self.assertEqual(c4["task"]["id"], t3["id"])

        details = get_task(t2["id"], db_path=self.db_path)
        self.assertGreaterEqual(len(details["logs"]), 3)
        all_tasks = list_tasks(db_path=self.db_path)
        self.assertEqual(len(all_tasks), 4)

    def test_phase5_doc_batch_execution(self) -> None:
        batch = run_doc_batch_task(self.docs_dir, db_path=self.db_path)
        self.assertEqual(batch["status"], "completed")
        self.assertEqual(batch["result"]["ingest"]["indexed"], 5)
        self.assertEqual(batch["result"]["ingest"]["deduplicated"], 1)


if __name__ == "__main__":
    unittest.main()
