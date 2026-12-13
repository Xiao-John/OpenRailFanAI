import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import workbench
from app.data import dict as dictionary, photo_spots


class RouteSpots(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "test.db"
        self.enterContext(patch.object(dictionary, "db_path", return_value=self.path))
        app = FastAPI()
        app.include_router(workbench.router, prefix="/api")
        self.client = self.enterContext(TestClient(app))

    def load(self):
        with sqlite3.connect(self.path) as conn:
            conn.executescript(photo_spots.SCHEMA)
            def insert(name, stations, *, lines=(), status="active", city="甲市", stamp="2026-11-01",
                       confidence="L2_verified", url="https://www.bilibili.com/read/cv123"):
                conn.execute("""INSERT INTO photo_spot_clean
                    (spot_id,url,name,city,stations_json,lines_json,subjects_json,status,confidence,evidence_json,pub_time,cleaned_at)
                    VALUES(?,?,?,?,?,?,'[]',?,?,'[]',?,?)""",
                    (str(conn.total_changes), url, name, city, json.dumps(stations) if isinstance(stations, list) else stations,
                     json.dumps(lines), status, confidence, stamp, "2026-12-01T12:30:00+00:00"))
            insert("天桥", ["苏州站", "上海虹桥"], lines=["沪宁城际"])
            insert("北站", ["苏州北"])
            insert("桥头", ["南京南站"], city="南京", confidence="L3_needs_review")
            insert("桥头", ["南京南"], city="南京", status="uncertain", stamp="2026-11-02")
            insert("桥头", ["上海虹桥"], city="上海", url="javascript:void(0)")
            insert("只知道线路", [], lines=["沪宁城际"])
            insert("旧桥", ["南京南"])
            insert("旧桥", [], status="fenced_or_closed", stamp="2026-10-01")
            insert("停车场", ["苏州"], status="fenced_or_closed")
            insert("南站", ["上海南"])
            insert("缺失字段", "oops")
            insert("其他站", [None, "上海", 1])

    def query(self, stations, **kwargs):
        result = self.client.post("/api/rail-route/spots", json={"stations": stations, **kwargs})
        self.assertEqual(result.status_code, 200, result.text[:80])
        return result.json()

    def test_order_exact_match_source_review_and_conflicting_closure(self):
        self.load()
        card = self.query(["南京南", "苏州", "上海虹桥", "苏州"], lines=["沪宁城际"])
        self.assertEqual(card["status"], "success")
        self.assertEqual([i["matched_station"] for i in card["items"]], ["南京南", "苏州", "上海虹桥"])
        self.assertEqual([i["station_index"] for i in card["items"]], [0, 1, 2])
        self.assertEqual([i["name"] for i in card["items"]], ["桥头", "天桥", "桥头"])
        self.assertEqual(card["excluded_closed"], 2)
        first, second, last = card["items"]
        self.assertEqual(first["status"], "uncertain")
        self.assertEqual(first["pub_time"], "2026-11-02")
        self.assertIn("2026-12-01", first["cleaned_at"])
        self.assertTrue(first["url"].startswith("https://"))
        self.assertEqual(second["matched_line"], "沪宁城际")
        self.assertEqual(last["url"], "")
        reverse = self.query(["上海虹桥", "苏州", "南京南"], limit=2)
        self.assertEqual(reverse["total"], 3)
        self.assertTrue(reverse["truncated"])
        self.assertEqual(reverse["shown"], 2)
        self.assertTrue(all(i["matched_station"] == "上海虹桥" for i in reverse["items"]))

    def test_exact_station_before_generic_suffix_and_older_schema(self):
        self.load()
        result = self.query(["苏州", "苏州站"])
        self.assertEqual(result["items"][0]["matched_station"], "苏州站")
        with sqlite3.connect(self.path) as conn:
            conn.execute("ALTER TABLE photo_spot_clean RENAME COLUMN cleaned_at TO legacy_stamp")
        self.assertEqual(self.query(["苏州"])["status"], "failed")

    def test_missing_database_empty_and_invalid_requests_are_separate(self):
        self.assertEqual(self.query(["北京"])["status"], "failed")
        self.assertFalse(self.path.exists())
        self.load()
        self.assertEqual(self.query(["北京"], lines=["沪宁城际"])["status"], "empty")
        for args in ({"stations": []}, {"stations": [" "]}, {"stations": ["苏州"] * 1025},
                     {"stations": "北京"}, {"stations": [None]}, {"stations": ["沪"], "limit": False},
                     {"stations": ["沪"], "lines": "京沪"}, {"stations": ["沪"], "limit": 61},
                     {"stations": ["沪"], "debug": True}):
            self.assertEqual(self.client.post("/api/rail-route/spots", json=args).status_code, 422)


if __name__ == "__main__":
    unittest.main()
