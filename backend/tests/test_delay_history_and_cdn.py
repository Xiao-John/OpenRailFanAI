"""Tests for multi-fallback CDN->GitHub updater and train.delay_history tool."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.tools import delay_history as DH
from app.tools import registry
from app.updates import github as G
from app.updates import software as S


class MultiFallbackUpdaterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        G.clear_metadata_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    async def test_metadata_prefers_cdn_and_falls_back_to_github(self):
        cdn_payload = [{"tag_name": "v2.2.3", "draft": False, "prerelease": False, "assets": []}]
        seen_hosts = []

        async def ok_cdn(request):
            seen_hosts.append(request.url.host)
            return httpx.Response(200, json=cdn_payload)

        original = httpx.AsyncClient
        with patch.object(G.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(ok_cdn), **kw)):
            res = await G.metadata(G.APP_REPO, "releases?per_page=100")
        self.assertEqual(res, cdn_payload)
        self.assertEqual(seen_hosts, [G.cdn_host()])

        # Now CDN & CF Pages return 502 -> falls back to api.github.com
        G.clear_metadata_cache()
        seen_hosts.clear()

        async def cdn_down(request):
            seen_hosts.append(request.url.host)
            if request.url.host in (G.cdn_host(), G.CF_PAGES_HOST):
                return httpx.Response(502)
            return httpx.Response(200, json=cdn_payload)

        with patch.object(G.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(cdn_down), **kw)):
            res = await G.metadata(G.APP_REPO, "releases?per_page=100")
        self.assertEqual(res, cdn_payload)
        self.assertEqual(seen_hosts, [G.cdn_host(), G.CF_PAGES_HOST, "api.github.com"])

    async def test_download_falls_back_from_cdn_to_github_and_verifies_sha256(self):
        blob = b"real-apk-bytes-123456"
        raw = {
            "id": 7,
            "name": "OpenRailFanAI-2.2.3-arm64-release.apk",
            "size": len(blob),
            "digest": "sha256:" + hashlib.sha256(blob).hexdigest(),
            "browser_download_url": "https://github.com/Xiao-John/OpenRailFanAI/releases/download/v2.2.3/OpenRailFanAI-2.2.3-arm64-release.apk",
        }
        info = G.asset_info(raw, G.APP_REPO, "v2.2.3", S.LIMIT)
        self.assertEqual(len(info["urls"]), 3)
        self.assertIn(G.cdn_host(), info["urls"][0])
        self.assertIn(G.CF_PAGES_HOST, info["urls"][1])
        self.assertIn("github.com", info["urls"][2])

        seen_hosts = []

        async def cdn_404_gh_ok(request):
            seen_hosts.append(request.url.host)
            if request.url.host in (G.cdn_host(), G.CF_PAGES_HOST):
                return httpx.Response(404)
            return httpx.Response(200, content=blob)

        original = httpx.AsyncClient
        with patch.object(G.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(cdn_404_gh_ok), **kw)):
            path = await G.download(info, self.root)
        self.assertEqual(path.read_bytes(), blob)
        self.assertEqual(seen_hosts, [G.cdn_host(), G.CF_PAGES_HOST, "github.com"])


class DelayHistoryToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_delay_history_tool_queries_train_station_and_leaderboard(self):
        sample = {
            "schema_version": 1,
            "generated_at": "2026-12-22T12:30:00+08:00",
            "window_days": 30,
            "dates_covered": ["20261222"],
            "trains": {
                "C125": {"samples": 4, "ontime_rate": 0.5, "delay_ge5_rate": 0.5, "delay_ge15_rate": 0.0, "avg_delay_min": 6.0, "p50_min": 0, "p90_min": 13, "max_min": 13}
            },
            "stations": {
                "VNP": {"name": "北京南", "samples": 20, "ontime_rate": 0.9, "delay_ge5_rate": 0.05, "delay_ge15_rate": 0.0, "avg_delay_min": 0.8, "p50_min": 0, "p90_min": 2, "max_min": 8}
            },
        }
        tool = registry.get("train.delay_history")
        self.assertIsNotNone(tool)
        with patch.object(DH, "fetch_delay_summary", return_value=sample):
            r_train = await tool.invoke({"train": "c125"})
            self.assertTrue(r_train.ok)
            self.assertTrue(r_train.data["found"])
            self.assertEqual(r_train.data["stats"]["p90_min"], 13)

            r_station = await tool.invoke({"station": "北京南站"})
            self.assertTrue(r_station.ok)
            self.assertTrue(r_station.data["found"])
            self.assertEqual(r_station.data["station_code"], "VNP")

            r_board = await tool.invoke({})
            self.assertTrue(r_board.ok)
            self.assertEqual(r_board.data["top_delayed_trains"][0]["train"], "C125")


if __name__ == "__main__":
    unittest.main()
