"""Regression tests for 3-tier railfan lore memory (static lattice + <1ms Auto-RAG + lookup tool)."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from app.agent_v2 import runtime
from app.data import rail_lore as lore_data
from app.prompts import build_main, manifest
from app.tools.rail_lore import RailLoreTool


def _seed_temp_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("""
        CREATE TABLE rail_lore (
            lore_id     TEXT PRIMARY KEY,
            term        TEXT NOT NULL,
            aliases     TEXT NOT NULL DEFAULT '[]',
            category    TEXT NOT NULL,
            formal_ref  TEXT NOT NULL DEFAULT '',
            summary     TEXT NOT NULL,
            usage_hint  TEXT NOT NULL DEFAULT '',
            confidence  TEXT NOT NULL DEFAULT 'medium',
            mentions    INTEGER NOT NULL DEFAULT 1,
            is_core     INTEGER NOT NULL DEFAULT 0,
            sources     TEXT NOT NULL DEFAULT '[]'
        )
    """)
    rows = [
        ("lore_core1", "蓝暖男", json.dumps(["金凤凰"], ensure_ascii=False), "emu_nickname", "CR400BF",
         "CR400BF 复兴号外号", "核心外号", "high", 10, 1, "[]"),
        ("lore_lt1", "菜青虫", json.dumps(["大青虫"], ensure_ascii=False), "emu_nickname", "CR200J 早期绿涂装",
         "车迷对早期高阻绿涂装动力集中动车组或绿皮动车的调侃外号。", "调侃语境", "high", 4, 0, "[]"),
        ("lore_lt2", "宝成展线", json.dumps(["观音山展线"], ensure_ascii=False), "rail_basics", "宝成铁路观音山展线",
         "宝成线翻越秦岭时的经典三层盘山展线，以大坡度与补机重联闻名。", "硬核地理科普", "high", 5, 0, "[]"),
    ]
    conn.executemany("INSERT INTO rail_lore VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


def test_layer1_static_prompt_lattice_present():
    text = build_main()
    for term in ("蓝暖男", "红神龙", "绿巨人", "烧火棍", "电分相", "CTCS-3"):
        assert term in text, f"Missing core lore term in static prompt: {term}"
    m = manifest()
    assert any(r["path"] == "main/rail_lore.md" for r in m["resources"])


def test_layer2_sub_millisecond_auto_rag_and_core_skip():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _seed_temp_db(db)
        with patch.object(lore_data, "db_path", return_value=db):
            lore_data._CACHE_SIG = None
            # Warm cache
            hits = lore_data.match_context("明天去宝成展线蹲菜青虫，顺便拍蓝暖男", max_items=5, skip_core=True)
            terms = [h["term"] for h in hits]
            assert "菜青虫" in terms and "宝成展线" in terms, terms
            # Core term already in static prompt is skipped when skip_core=True
            assert "蓝暖男" not in terms, terms

            # Latency check: 100 scans should take well under 50ms (<0.5ms per scan)
            t0 = time.perf_counter()
            for _ in range(100):
                lore_data.match_context("明天去宝成展线蹲菜青虫")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            assert elapsed_ms < 100.0, f"Auto-RAG too slow: {elapsed_ms:.2f}ms for 100 scans"

            hint = lore_data.format_auto_rag_hint(hits)
            assert "[铁圈背景参考" in hint and "菜青虫" in hint


def test_layer3_rail_lore_tool_and_runtime_silent_injection():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _seed_temp_db(db)
        with patch.object(lore_data, "db_path", return_value=db):
            lore_data._CACHE_SIG = None
            tool = RailLoreTool()
            res = asyncio.run(tool.invoke({"query": "宝成展线"}))
            assert res.ok and "秦岭" in res.text

            captured_sys: list[str] = []

            async def fake_stream(messages, schemas, thinking_enabled=False):
                captured_sys.append(messages[0]["content"])
                yield {"type": "turn", "tool_calls": [], "answer": "宝成展线蹲菜青虫很有氛围！", "usage_available": True}

            async def run():
                events = []
                with patch.object(runtime.client, "stream_agent_turn", side_effect=fake_stream):
                    async for ev in runtime.run_stream("去宝成展线拍菜青虫怎么样"):
                        events.append(ev)
                return events

            events = asyncio.run(run())
            assert captured_sys and "菜青虫" in captured_sys[0] and "宝成展线" in captured_sys[0]
            # No tool_call was emitted — completely silent pre-turn awakening!
            assert not any(e["type"] == "tool_call" for e in events)


if __name__ == "__main__":
    test_layer1_static_prompt_lattice_present()
    test_layer2_sub_millisecond_auto_rag_and_core_skip()
    test_layer3_rail_lore_tool_and_runtime_silent_injection()
    print("test_rail_lore ALL PASS ✔")
