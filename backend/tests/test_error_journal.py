"""Tests for OpenRailFanAI structured error journal & diagnostics API."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app import error_journal
from app.main import app


class ErrorJournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._old_env = os.environ.get("ORFA_ERROR_LOG_PATH")
        os.environ["ORFA_ERROR_LOG_PATH"] = str(Path(self.tmp.name) / "errors.jsonl")
        error_journal.clear_errors()

    def tearDown(self):
        error_journal.clear_errors()
        if self._old_env is None:
            os.environ.pop("ORFA_ERROR_LOG_PATH", None)
        else:
            os.environ["ORFA_ERROR_LOG_PATH"] = self._old_env

    def test_secret_redaction_and_structured_record(self):
        try:
            raise RuntimeError("Upstream failed with sk-abcdef1234567890xyz and Authorization: Bearer tok_super_secret_value_123456")
        except RuntimeError as exc:
            entry = error_journal.record_error(
                exc,
                source="tool:ticket_query",
                category="upstream",
                user_message="查票失败",
                context={"api_key": "sk-secret999999999999", "train": "G1"},
            )
        self.assertTrue(entry["error_id"].startswith("ERR-"))
        self.assertEqual(entry["exc_type"], "RuntimeError")
        self.assertNotIn("sk-abcdef1234567890xyz", entry["detail"])
        self.assertNotIn("tok_super_secret_value_123456", entry["detail"])
        self.assertNotIn("sk-secret999999999999", entry["detail"])
        self.assertIn("[REDACTED", entry["detail"])
        self.assertIn("tool:ticket_query", entry["detail"])

        items = error_journal.list_errors(limit=10)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["error_id"], entry["error_id"])

    def test_diagnostics_api_endpoints(self):
        try:
            raise ValueError("invalid train code")
        except ValueError as exc:
            error_journal.record_error(exc, source="agent_runtime", category="config")

        client = TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8000")
        res = client.get("/api/diagnostics/errors")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["errors"][0]["exc_type"], "ValueError")

        clr = client.post("/api/diagnostics/errors/clear")
        self.assertEqual(clr.status_code, 200)
        self.assertEqual(client.get("/api/diagnostics/errors").json()["count"], 0)

        # Non-loopback clients must be rejected
        remote = TestClient(app, client=("8.8.8.8", 50000), base_url="http://127.0.0.1:8000")
        self.assertEqual(remote.get("/api/diagnostics/errors").status_code, 403)


if __name__ == "__main__":
    unittest.main()
