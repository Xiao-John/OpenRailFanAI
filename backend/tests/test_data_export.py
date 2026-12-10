"""Tests for local dict.db filtered data export (engine, Agent tool, and workbench HTTP API)."""
from __future__ import annotations

import csv
import io
import json
import unittest

from fastapi.testclient import TestClient

from app.agent_v2 import tools as agent_tools
from app.data import data_export
from app.main import app


class DataExportEngineTests(unittest.TestCase):
    def test_list_datasets_exposes_core_tables(self):
        datasets = data_export.list_datasets()
        ids = {d["id"]: d for d in datasets}
        for required in ("emu_archive", "station_profile", "photo_spot_clean", "rail_lore", "line_station", "line_master"):
            self.assertIn(required, ids)
            self.assertGreater(ids[required]["total_rows"], 0)
            self.assertTrue(ids[required]["columns"])
            self.assertTrue(ids[required]["filter_fields"])

    def test_query_dataset_with_multi_value_filter_and_csv_default(self):
        res = data_export.query_dataset(
            "emu_archive",
            filters={"bureau": "上海,北京", "model": "CR400BF"},
            columns=["trainset_no", "model", "bureau", "depot"],
            limit=25,
        )
        self.assertEqual(res["dataset"], "emu_archive")
        self.assertEqual(res["columns"], ["trainset_no", "model", "bureau", "depot"])
        self.assertGreater(res["total_matched"], 0)
        self.assertLessEqual(res["exported_rows"], 25)
        for row in res["rows"]:
            self.assertIn("CR400BF", str(row["model"]))
            self.assertTrue("上海" in str(row["bureau"]) or "北京" in str(row["bureau"]))

        raw, mime, filename = data_export.serialize_export(res)  # default csv
        self.assertEqual(filename, "openrailfanai_emu_archive.csv")
        self.assertIn("text/csv", mime)
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CSV should include UTF-8 BOM for Excel/WPS")
        parsed = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(len(parsed), res["exported_rows"])
        self.assertEqual(list(parsed[0].keys()), ["trainset_no", "model", "bureau", "depot"])

    def test_serialize_json_and_jsonl(self):
        res = data_export.query_dataset("rail_lore", keyword="猪", limit=5)
        self.assertGreater(res["exported_rows"], 0)

        raw_json, mime_json, name_json = data_export.serialize_export(res, fmt="json")
        self.assertEqual(name_json, "openrailfanai_rail_lore.json")
        self.assertIn("application/json", mime_json)
        obj = json.loads(raw_json.decode("utf-8"))
        self.assertEqual(len(obj["rows"]), res["exported_rows"])

        raw_jsonl, _, name_jsonl = data_export.serialize_export(res, fmt="jsonl")
        self.assertEqual(name_jsonl, "openrailfanai_rail_lore.jsonl")
        lines = [ln for ln in raw_jsonl.decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), res["exported_rows"])
        json.loads(lines[0])

    def test_rejects_unknown_dataset_columns_and_filter_fields(self):
        with self.assertRaises(ValueError):
            data_export.query_dataset("sqlite_master")
        with self.assertRaises(ValueError):
            data_export.query_dataset("emu_archive", columns=["trainset_no; DROP TABLE emu_archive"])
        with self.assertRaises(ValueError):
            data_export.query_dataset("emu_archive", filters={"nonexistent_col": "x"})
        with self.assertRaises(ValueError):
            res = data_export.query_dataset("rail_lore", limit=1)
            data_export.serialize_export(res, fmt="xlsx")


class DataExportAgentAndApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_tool_local_data_export_registered_and_runs(self):
        specs = {s["function"]["name"] for s in agent_tools.schemas()}
        self.assertIn("local_data_export", specs)

        args = agent_tools.validate(
            "local_data_export",
            {"dataset": "rail_lore", "keyword": "猪", "limit": 5},
        )
        self.assertEqual(args["format"], "csv")
        out = await agent_tools.execute("local_data_export", args)
        self.assertEqual(out["status"], "ok")
        self.assertIn("rail_lore", out["summary"])
        first_data = out["observation"]["results"][0]["data"]
        self.assertEqual(first_data["format"], "csv")
        self.assertGreater(first_data["exported_rows"], 0)
        self.assertTrue(first_data.get("inline_content"))

    def test_workbench_http_endpoints(self):
        client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        resp_list = client.get("/api/data-export/datasets")
        self.assertEqual(resp_list.status_code, 200)
        self.assertTrue(resp_list.json().get("datasets"))

        resp_preview = client.post(
            "/api/data-export/preview",
            json={"dataset": "emu_archive", "filters": {"model": "CR400AF"}, "limit": 10},
        )
        self.assertEqual(resp_preview.status_code, 200)
        body = resp_preview.json()
        self.assertEqual(body["format"], "csv")
        self.assertGreater(body["exported_rows"], 0)
        self.assertTrue(body["preview_rows"])

        resp_dl = client.post(
            "/api/data-export/download",
            json={"dataset": "emu_archive", "filters": {"model": "CR400AF"}, "limit": 10},
        )
        self.assertEqual(resp_dl.status_code, 200)
        self.assertEqual(resp_dl.headers.get("X-Export-Filename"), "openrailfanai_emu_archive.csv")
        self.assertTrue(resp_dl.content.startswith(b"\xef\xbb\xbf"))

        # Non-loopback host must be rejected by local_mutation
        resp_remote = client.post(
            "/api/data-export/download",
            json={"dataset": "emu_archive", "limit": 5},
            headers={"Host": "example.com"},
        )
        self.assertEqual(resp_remote.status_code, 403)

    def test_android_workbench_capability_argument_contracts(self):
        """Ensure every direct tool payload sent by Android WorkbenchExtraTools passes schema validation."""
        for name, args in (
            ("train_schedule", {"train": "G1"}),
            ("ticket_query", {"from_station": "北京", "to_station": "上海"}),
            ("emu_routing", {"train": "G1"}),
            ("emu_routing", {"emu_no": "CR400BF-5001"}),
            ("photo_spot_search", {"location": "北京", "limit": 12}),
            ("rail_knowledge_lookup", {"query": "*", "category": "emu_nickname", "limit": 15}),
            ("local_data_export", {"dataset": "emu_archive", "limit": 500}),
        ):
            validated = agent_tools.validate(name, args)
            self.assertIsInstance(validated, dict)

        # Category-only browsing must return non-empty rail_lore entries
        from app.data import rail_lore
        hits = rail_lore.search_knowledge("*", category="emu_nickname", limit=10)
        self.assertGreater(len(hits), 0)
        self.assertTrue(all(h["category"] == "emu_nickname" for h in hits))


if __name__ == "__main__":
    unittest.main()
