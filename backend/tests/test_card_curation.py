"""Regression tests for AI-controlled card curation and photo_spots projection."""
from __future__ import annotations

import asyncio
from unittest.mock import patch

from app.agent_v2 import card_curation, projection, runtime


def _sample_spots(n: int = 6) -> list[dict]:
    names = ["永定门外天桥", "北京西站南广场天桥", "双桥东站天桥", "清河站西侧高架", "丰台西编组站外围", "星火站东侧路桥"]
    return [
        {
            "spot_id": f"bj_{i+1}",
            "name": names[i],
            "city": "北京",
            "status": "active",
            "stations": ["北京南站"],
            "lines": ["京沪高铁"],
            "url": f"https://example.com/article/{i+1}",
        }
        for i in range(n)
    ]


def test_explicit_directive_selects_exact_spots_and_strips_tag():
    card = {
        "card_id": "tc_1:0",
        "kind": "photo_spots",
        "status": "success",
        "scope": "北京",
        "requested_limit": 3,
        "clean_spots": _sample_spots(6),
        "documents": [{"url": f"https://example.com/article/{i+1}", "title": f"攻略{i+1}"} for i in range(6)],
    }
    raw_answer = (
        "北京推荐这三个机位：\n1. 永定门外天桥\n2. 双桥东站天桥\n3. 清河站西侧高架\n"
        '<!--cards:{"show":["tc_1:0"],"spots":["bj_1","bj_3","bj_4"]}-->'
    )
    cleaned, curated = card_curation.curate(raw_answer, [card])
    assert "<!--cards:" not in cleaned
    assert len(curated) == 1
    names = [s["name"] for s in curated[0]["clean_spots"]]
    assert names == ["永定门外天桥", "双桥东站天桥", "清河站西侧高架"], names
    # Only referenced source docs remain
    assert len(curated[0]["documents"]) == 3


def test_explicit_directive_can_suppress_all_cards():
    card = {"card_id": "tc_1:0", "kind": "photo_spots", "status": "success", "clean_spots": _sample_spots(4)}
    cleaned, curated = card_curation.curate('只是概念解释，无需弹卡。\n<!--cards:{"show":[]}-->', [card])
    assert cleaned == "只是概念解释，无需弹卡。"
    assert curated == []


def test_inline_marker_preserves_following_markdown():
    text = '第一段\n<!--cards:{"show":[]}-->\n### 进一步分析\n保留这一段'
    cleaned, _ = card_curation.curate(text, [])
    assert cleaned == '第一段\n\n### 进一步分析\n保留这一段'


def test_card_selection_is_local_to_each_insertion():
    card = {"kind": "photo_spots", "card_id": "tc_1:0", "clean_spots": _sample_spots()}
    assert card_curation.curate("清河站西侧高架", [card]) == ("清河站西侧高架", [])
    raw = ('北边<!--cards:{"show":["tc_1:0"],"spots":["bj_4"]}-->'
           '南边<!--cards:{"show":["unknown","tc_1:0"],"spots":["永定门外天桥"]}-->'
           '<!--cards:{"show":["tc_1:0"],"spots":["bj_4"]}-->'
           '<!--cards:{"show":["tc_1:0"],"spots":["无效"]}-->完')
    intro, first, transition, second, end = card_curation.compose(raw, [card])
    assert (intro, transition, end) == ("北边", "南边", "完")
    assert first["card_id"] != second["card_id"]
    assert [sp["spot_id"] for sp in first["clean_spots"]] == ["bj_4"]
    assert [sp["spot_id"] for sp in second["clean_spots"]] == ["bj_1"]
    assert len(card["clean_spots"]) == 6


def test_batch_can_be_shown_whole_or_as_individual_schedules():
    batch = {"kind": "train_schedule_batch", "card_id": "tc_1:0", "items": [
        {"kind": "train_schedule", "train_code": code, "stops": [{"station": "北京南"}]}
        for code in ("G1", "G3")
    ]}
    summary, = card_curation.summarize_cards_for_observation([batch])
    first, second = [item["card_id"] for item in summary["items"]]
    assert all("stops" not in item for item in summary["items"])
    def show(cid):
        return '<!--cards:{"show":["' + cid + '"]}-->'
    assert card_curation.compose(show("tc_1:0"), [batch]) == [batch]
    blocks = card_curation.compose(show(second) + "再看另一趟" + show(first), [batch])
    assert [blocks[0]["train_code"], blocks[2]["train_code"]] == ["G3", "G1"]
    assert blocks[2]["stops"] == [{"station": "北京南"}]
    assert "card_id" not in batch["items"][0]


def test_projection_projects_photo_spot_search_into_card():
    receipt = {
        "tool": "photo.spot",
        "status": "ok",
        "query_context": {"location": "北京", "limit": 3},
        "sources": ["https://example.com/article/1"],
        "data": {
            "scope": "北京",
            "clean_spots": _sample_spots(5),
            "spot_docs": [{"url": "https://example.com/article/1", "title": "北京机位"}],
        },
    }
    cards = projection.project("photo_spot_search", [receipt])
    assert len(cards) == 1
    assert cards[0]["kind"] == "photo_spots"
    assert cards[0]["requested_limit"] == 3
    assert len(cards[0]["clean_spots"]) == 5


def test_runtime_places_trailing_card_after_answer():
    turns = iter([
        {
            "type": "turn",
            "tool_calls": [{"id": "c1", "name": "photo_spot_search", "arguments": {"location": "北京", "limit": 3}}],
            "answer": "",
            "usage_available": True,
        },
        {
            "type": "turn",
            "tool_calls": [],
            "answer": '为你挑选北京 3 个机位：永定门外天桥、双桥东站天桥、清河站西侧高架。\n<!--cards:{"show":["tc_1:0"],"spots":["bj_1","bj_3","bj_4"]}-->',
            "usage_available": True,
        },
    ])

    async def fake_stream_turn(messages, schemas, thinking_enabled=False):
        yield next(turns)

    async def fake_execute(name, arguments, user_context=None):
        return {
            "status": "ok",
            "summary": "命中 6 个机位",
            "sources": ["https://example.com/article/1"],
            "cards": [{
                "kind": "photo_spots",
                "status": "success",
                "scope": "北京",
                "requested_limit": 3,
                "clean_spots": _sample_spots(6),
                "documents": [],
            }],
            "observation": {"status": "ok", "results": []},
        }

    async def run():
        events = []
        with patch.object(runtime.client, "stream_agent_turn", side_effect=fake_stream_turn), \
             patch.object(runtime.tools, "execute", side_effect=fake_execute):
            async for ev in runtime.run_stream("随便说三个北京的机位"):
                events.append(ev)
        return events

    events = asyncio.run(run())
    types = [e["type"] for e in events]
    assert "display_result" in types and "answer" in types
    assert types.index("tool_result") < types.index("answer") < types.index("display_result")
    card_ev = next(e["card"] for e in events if e["type"] == "display_result")
    assert [s["spot_id"] for s in card_ev["clean_spots"]] == ["bj_1", "bj_3", "bj_4"]
    done = events[-1]
    assert "<!--cards:" not in done["answer"]
    assert len(done["display_results"]) == 1
    assert len(done["display_results"][0]["clean_spots"]) == 3


if __name__ == "__main__":
    test_explicit_directive_selects_exact_spots_and_strips_tag()
    test_explicit_directive_can_suppress_all_cards()
    test_inline_marker_preserves_following_markdown()
    test_card_selection_is_local_to_each_insertion()
    test_batch_can_be_shown_whole_or_as_individual_schedules()
    test_projection_projects_photo_spot_search_into_card()
    test_runtime_places_trailing_card_after_answer()
    print("test_card_curation ALL PASS ✔")
