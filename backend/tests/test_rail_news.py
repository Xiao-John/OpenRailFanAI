"""Controlled fixtures for both publisher layouts, caching and zero-model chat."""
import asyncio
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent_v2 import actions, runtime, tools
from app.api import chat, workbench
from app.tools import rail_news as news


DAY = "2026-12-13"


def report(title="新线联调联试", n=10, day=DAY):
    return (f'<div class="details-l"><a href="http://www.peoplerail.com/rail/show-2934-{n}-1.html" '
            f'title="{title}">短标题</a><!--<p class="rq fr">{day}</p>--></div>')


def notice(title="成都局加开旅客列车公告", n=2, day=DAY):
    return (f'<li><a href="../zxdt_news/202612/t20261212_{n}.html" title="{title}">加开...</a>'
            f'<!--0-->　<span class="zxdt_time_in">({day})</span></li>')


class RailNews(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data_state.db"
        self.enterContext(patch.object(news, "_cache_path", return_value=self.path))
        self.clock = self.enterContext(patch.object(news, "_now", return_value=1797168000.0))
        self.enterContext(patch.object(news, "_LAST_GOOD", {}))
        self.enterContext(patch.object(news, "railway_today", return_value=date.fromisoformat(DAY)))
        self.pages = {"report": report(), "notice": notice()}

        async def response(url, *, max_bytes, headers):
            self.assertLessEqual(max_bytes, 512 * 1024)
            feed = next(key for key, value in news.FEEDS.items() if value.index == url)
            body = self.pages[feed]
            if isinstance(body, Exception):
                raise body
            await asyncio.sleep(0)
            return body if isinstance(body, tuple) else (body, False)

        self.fetch = self.enterContext(patch.object(news, "get_text_ex", new_callable=AsyncMock, side_effect=response))
        app = FastAPI()
        app.include_router(workbench.router, prefix="/api")
        app.include_router(chat.router, prefix="/api")
        self.client = self.enterContext(TestClient(app))

    def get(self, **params):
        resp = self.client.get("/api/rail-news", params=params)
        self.assertEqual(resp.status_code, 200, resp.text[:200])
        return resp.json()["cards"][0]

    def test_publisher_layouts_and_original_links(self):
        rows = news.parse_headlines("report", report("新线 &amp; 车站") +
                                    report(day="2026-02-30") + report().replace("www.peoplerail.com", "example.org") +
                                    report().replace("http:", "file:"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["topic"], "建设")
        self.assertEqual(rows[0]["title"], "新线 & 车站")
        self.assertEqual(rows[0]["url"], "https://www.peoplerail.com/rail/show-2934-10-1.html")
        rows = news.parse_headlines("notice", notice() + notice().replace("../zxdt_news", ".")
                                    .replace('title="成都局加开旅客列车公告"', "").replace("加开...", "加开<b>列车</b>") +
                                    notice().replace("../zxdt_news", "//example.org/mormhweb/zxdt_news") +
                                    notice().replace("2026-12-13", "2026-12-32"))
        self.assertEqual([x["title"] for x in rows], ["成都局加开旅客列车公告", "加开列车"])
        self.assertEqual(rows[1]["url"], "https://www.12306.cn/mormhweb/zxdt/202612/t20261212_2.html")

    def test_sort_interleave_duplicate_expiry_and_filter(self):
        self.pages["report"] += (report() + report("新线 联调联试", 11) + report("G1 提速", 12) +
                                 report("明日公告", 13, "2026-12-14") + report("旧数据", 14, "2026-11-13") +
                                 report("月内边界", 15, "2026-11-14"))
        self.pages["notice"] += notice("上周开行", 7, "2026-12-06")
        card = self.get(limit=3)
        self.assertEqual(card["status"], "success")
        self.assertTrue(card["truncated"])
        self.assertEqual(card["limit"], 3)
        self.assertEqual((card["total"], card["shown"]), (5, 3))
        self.assertEqual([i["channel"] for i in card["items"]], ["report", "notice", "report"])
        self.assertEqual(self.get(keyword="g1")["items"][0]["title"], "G1 提速")
        self.assertEqual(self.get(channel="notice", keyword="成都")["total"], 1)
        self.assertEqual(self.get(keyword="不存在")["status"], "empty")
        self.assertEqual(self.fetch.await_count, 2)

    def test_channel_outage_stale_timestamp_expiry_and_recovery(self):
        initial = self.get()
        fetched = initial["feeds"][0]["fetched_at"]
        self.assertTrue(fetched)
        self.pages["report"] = OSError("offline")
        self.pages["notice"] = (notice(), True)
        card = self.get(refresh=True)
        self.assertEqual(card["status"], "partial")
        self.assertEqual([f["state"] for f in card["feeds"]], ["stale", "stale"])
        self.assertEqual(card["feeds"][0]["fetched_at"], fetched)
        self.assertEqual(self.get()["status"], "partial")
        self.clock.return_value += 86401
        failed = self.get()
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["items"], [])
        self.assertFalse(failed["partial"])
        self.assertTrue(all(f["state"] == "failed" for f in failed["feeds"]))
        self.pages["notice"] = notice()
        partial = self.get()
        self.assertEqual(partial["status"], "partial")
        self.assertEqual([i["source"] for i in partial["items"]], ["铁路12306"])
        self.assertIn("人民铁道网", partial["message"])
        self.pages["report"] = report()
        self.assertEqual(self.get(refresh=True)["status"], "success")

    def test_restart_expiry_unfiltered_disk_cache_and_newer_snapshot_wins(self):
        from app.data_sync.store import Store
        store = Store(self.path)
        job = store.enqueue("gtfs")
        initial = self.get(channel="report", keyword="没有这个词")
        self.assertEqual(initial["status"], "empty")
        stamp = initial["feeds"][0]["fetched_at"]
        self.assertNotIn("没有这个词".encode(), self.path.read_bytes())
        old = news._load_snapshot(self.path, "report")
        news._LAST_GOOD.clear()
        self.clock.return_value += 899
        self.pages["report"] = OSError()
        cached = self.get(channel="report")
        self.assertEqual(cached["items"][0]["title"], "新线联调联试")
        self.assertEqual(cached["feeds"][0]["state"], "cached")
        self.assertEqual(self.fetch.await_count, 1)
        news._LAST_GOOD.clear()
        self.clock.return_value += 1
        fallback = self.get(channel="report")
        self.assertEqual(fallback["feeds"][0]["state"], "stale")
        self.assertEqual(fallback["feeds"][0]["fetched_at"], stamp)
        self.assertEqual(self.fetch.await_count, 2)
        self.pages["report"] = report("新一期报道")
        self.get(channel="report", refresh=True)
        news._save_snapshot(self.path, "report", old)
        news._save_snapshot(self.path, "report", news.Snapshot(old.headlines, old.sampled, stale=True))
        news._LAST_GOOD.clear()
        saved = self.get(channel="report")
        self.assertEqual(saved["feeds"][0]["state"], "cached")
        self.assertEqual(saved["items"][0]["title"], "新一期报道")
        self.assertEqual(store.job(job["id"])["state"], "queued")
        news._LAST_GOOD.clear()
        self.clock.return_value += 86400
        self.pages["report"] = OSError()
        self.assertEqual(self.get(channel="report")["status"], "failed")

    def test_corrupt_cache_busy_database_and_clock_rollback_do_not_block_live_reads(self):
        self.get(channel="notice")
        with sqlite3.connect(self.path) as conn:
            for raw in ("not-json", '[[1,2,3]]', '[["旧标题","2026-12-13","https://example.org/"]]', "{}"):
                conn.execute("UPDATE rail_news_snapshot SET items=?", (raw,))
                conn.commit()
                self.assertIsNone(news._load_snapshot(self.path, "notice"))
            conn.execute("BEGIN EXCLUSIVE")
            news._LAST_GOOD.clear()
            self.assertEqual(self.get(channel="notice")["feeds"][0]["state"], "live")
            conn.rollback()
        self.clock.return_value -= 60
        self.assertEqual(self.get(channel="notice")["feeds"][0]["state"], "live")
        self.assertEqual(news._load_snapshot(self.path, "notice").sampled, self.clock.return_value)
        self.assertEqual(self.fetch.await_count, 3)

    def test_unparsable_source_does_not_hide_other_channel(self):
        self.pages["notice"] = "<html>重新加载</html>"
        self.assertEqual(self.get()["status"], "partial")
        empty = self.get(keyword="深圳")
        self.assertEqual(empty["status"], "empty")
        self.assertTrue(empty["partial"])
        self.assertIn("铁路12306", empty["message"])
        self.assertEqual(self.get(channel="notice")["status"], "failed")

    def test_shared_requests_are_independent_of_search_terms(self):
        async def run():
            return await asyncio.gather(*(news.RailNewsTool().invoke({"keyword": term})
                                          for term in ["成都", "新线", "北京", "新线"]))
        values = asyncio.run(run())
        self.assertEqual([v.total for v in values], [1, 1, 0, 1])
        self.assertEqual(self.fetch.await_count, 2)
        values[0].data["items"][0]["title"] = "已改动"
        self.assertIn("成都", self.get(channel="notice")["items"][0]["title"])

    def test_validation_and_exact_command(self):
        for params in ({"limit": 0}, {"limit": 21}, {"channel": "other"}, {"keyword": "长" * 41}):
            self.assertEqual(self.client.get("/api/rail-news", params=params).status_code, 422)
        for text in ["铁路新闻解读", "分析铁路新闻", "铁路新闻：", "铁路新闻：\n成都", "铁路新闻：" + "长" * 41]:
            self.assertIsNone(actions.news_command(text))
        self.assertEqual(actions.news_command(" 铁路新闻: 成都 "), {"kind": "rail_news", "keyword": "成都"})
        with self.assertRaises(ValueError):
            actions.resolve({"kind": "rail_news", "url": "https://example.org/"})
        self.assertIn("rail_news", [s["function"]["name"] for s in tools.schemas()])
        self.fetch.assert_not_called()

    def test_publisher_deadline_is_shared_and_preserves_the_other_source(self):
        async def read(url, **kwargs):
            if url == news.FEEDS["report"].index:
                await asyncio.Future()
            return (notice(), False)

        self.fetch.side_effect = read
        with patch.object(news, "_FETCH_TIMEOUT", 0.25):
            card = self.get()
        self.assertEqual(card["status"], "partial")
        self.assertEqual([feed["state"] for feed in card["feeds"]], ["failed", "live"])
        self.assertEqual(self.fetch.await_count, 2)
        self.assertEqual(card["items"][0]["channel"], "notice")
        self.assertIn("1 条客运公告", card["message"])

    def test_retry_transient_failure_once_and_leave_publisher_errors_alone(self):
        self.fetch.side_effect = [httpx.ReadError("broken connection"), (report(), False)]
        self.assertEqual(self.get(channel="report")["status"], "success")
        self.assertEqual(self.fetch.await_count, 2)
        self.fetch.side_effect = [TimeoutError(), TimeoutError()]
        self.assertEqual(self.get(channel="report", refresh=True)["feeds"][0]["state"], "stale")
        self.assertEqual(self.fetch.await_count, 4)
        self.fetch.side_effect = [httpx.HTTPStatusError("busy", request=httpx.Request("GET", "https://www.12306.cn/"),
                                                      response=httpx.Response(503))]
        self.assertEqual(self.get(channel="notice")["status"], "failed")
        self.assertEqual(self.fetch.await_count, 5)

    def test_model_invoked_news_respects_card_selection(self):
        async def run(show):
            turns = iter([
                {"type": "turn", "tool_calls": [{"id": "n1", "name": "rail_news",
                 "arguments": {"channel": "notice", "keyword": "成都", "limit": 1}}],
                 "answer": "", "usage_available": True},
                {"type": "turn", "tool_calls": [], "usage_available": True,
                 "answer": "成都局发布了加开列车的公告。\n<!--cards:" + json.dumps({"show": show}) + "-->"},
            ])

            async def fake_turn(messages, schemas, thinking_enabled=False):
                if messages[-1]["role"] == "tool":
                    self.assertIn("成都局加开旅客列车公告", messages[-1]["content"])
                yield next(turns)

            with patch.object(runtime.client, "stream_agent_turn", side_effect=fake_turn):
                return [e async for e in runtime.run_stream("最近成都局有什么客运公告？",
                                                            client_capabilities=["rail_news_v1"])]

        for requested in (["tc_1:0"], []):
            events = asyncio.run(run(requested))
            self.assertIsNone(events[-1]["error"])
            self.assertNotIn("<!--cards", events[-1]["answer"])
            cards = [ev["card"] for ev in events if ev["type"] == "display_result"]
            self.assertEqual([card["card_id"] for card in cards], requested)
            if requested:
                self.assertEqual(cards[0]["limit"], 1)
                self.assertEqual(cards[0]["channel"], "notice")
                self.assertEqual(cards[0]["items"][0]["title"], "成都局加开旅客列车公告")

    def test_zero_model_http_and_stream_compatibility(self):
        with patch("app.llm.client.stream_agent_turn", side_effect=AssertionError("unused")) as llm:
            result = self.client.post("/api/chat", json={"message": "铁路新闻"}).json()
            self.assertIsNone(result.get("error"), result)
            self.assertEqual(result["usage"]["total_tokens"], 0)
            self.assertEqual(result["intent"], "news")
            self.assertIn("1 条行业报道、1 条客运公告", result["answer"])
            self.assertIn("匹配 2 条", result["tool_steps"][0]["summary"])
            self.assertIn("新线联调联试", result["answer"])
            self.assertIn("[原文](https://www.peoplerail.com/rail/show-2934-10-1.html)", result["answer"])
            self.assertIn("rail_news_v1", self.client.get("/api/sessions").json()["supported_client_capabilities"])
            stream = self.client.post("/api/chat/stream", json={
                "message": "铁路新闻：成都", "client_capabilities": ["rail_news_v1"],
            })
            events = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
            self.assertEqual(events[-1]["type"], "done")
            self.assertIsNone(events[-1]["error"])
            card = next(e["card"] for e in events if e["type"] == "display_result")
            self.assertEqual(card["kind"], "rail_news")
            self.assertEqual(card["items"][0]["source"], "铁路12306")
            self.assertEqual(len(card["items"]), 1)
            self.assertNotIn("成都局加开旅客列车公告", events[-1]["answer"])
            self.assertEqual(events[-1]["usage"]["total_tokens"], 0)
            llm.assert_not_called()


if __name__ == "__main__":
    unittest.main()
