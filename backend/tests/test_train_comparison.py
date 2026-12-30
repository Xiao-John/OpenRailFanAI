"""Model layout, evidence binding and the public event contract."""
import json
import unittest
from unittest.mock import patch

from app.agent_v2 import actions, card_curation, output, runtime, train_comparison


def schedule(code, start, end, *, destination="上海虹桥", day="2026-12-29"):
    return {"kind": "train_schedule", "status": "success", "train_code": code,
            "date": day, "time_basis": "reference", "schedule_type": "图定时刻",
            "from_station": "北京南", "to_station": destination,
            "sources": ["local"], "start_time": "06:30", "arrive_time": end,
            "stops": [{"station": "北京南", "start_time": "06:30"},
                      {"station": "南京南", "start_time": start},
                      {"station": destination, "arrive_time": end}]}


def batch():
    return {"kind": "train_schedule_batch", "card_id": "tc_1:0", "items": [
        schedule("G1", "10:15", "11:24"), schedule("G3", "10:19", "11:33", destination="上海"),
        schedule("G7", "12:26", "13:37")]}


def marker(layout, refs=None, **extra):
    spec = {"from": "南京南站", "to": "上海虹桥", "layout": layout, **extra}
    return "<!--cards:" + json.dumps({"show": refs or ["tc_1:0"], "compare": spec}, ensure_ascii=False) + "-->"


class ComparisonTests(unittest.TestCase):
    def test_model_controls_groups_and_reference_order_not_data(self):
        raw = marker([["latest", "fastest"], "timeline", "sort", "after", "actions"],
                     ["tc_1:0:item:2", "tc_1:0:item:0"], sort="arrival", after="12:00",
                     trains=[{"train_code": "G404", "departure": 9999}])
        card, = card_curation.compose(raw, [batch()])
        self.assertEqual(card["layout"], [["latest", "fastest"], ["timeline"], ["sort"], ["after"], ["actions"]])
        self.assertEqual(card["sort"], "arrival")
        self.assertEqual(card["after"], 720)
        self.assertEqual([(t["train_code"], t["departure"], t["duration"]) for t in card["trains"]],
                         [("G7", 746, 71), ("G1", 615, 69)])
        self.assertEqual(card["sources"], ["local"])

    def test_other_station_in_same_city_cannot_substitute(self):
        card, = card_curation.compose(marker(["table", "before"], before="14:00"), [batch()])
        self.assertEqual(card["before"], 840)
        self.assertEqual(card["status"], "partial")
        self.assertEqual([r["train_code"] for r in card["omitted"]], ["G3"])
        self.assertEqual([r["train_code"] for r in card["trains"]], ["G1", "G7"])
        self.assertEqual(card["from_station"], "南京南")

    def test_unavailable_mixed_date_reversed_or_duplicate_stations(self):
        for reason in ("date", "basis", "missing", "direction", "repeat"):
            data = batch()
            train = data["items"][2]
            if reason == "date":
                train["date"] = "2026-12-30"
            if reason == "basis":
                train["time_basis"] = "stations_only"
            if reason == "missing":
                train["stops"][1]["start_time"] = None
            if reason == "direction":
                train["stops"].reverse()
            if reason == "repeat":
                train["stops"].append({"station": "南京南", "start_time": "15:00"})
            with self.subTest(reason):
                card, = card_curation.compose(marker(["table"]), [data])
                self.assertEqual([t["train_code"] for t in card["trains"]], ["G1"])
                self.assertEqual(len(card["omitted"]), 2)

    def test_layout_validation_and_legacy_fallback(self):
        data = batch()
        for invalid in (None, {}, "table", ["sort"], [["fake", {"x": 1}]]):
            self.assertEqual(card_curation.compose(marker(invalid), [data]), [data])
        raw = marker(["after", "table", "table", "code", "actions"], sort={}, after="10:72")
        card, = card_curation.compose(raw, [data])
        self.assertEqual(card["layout"], [["after"], ["table"], ["actions"]])
        self.assertIsNone(card["after"])
        self.assertEqual(card["sort"], "departure")
        self.assertEqual(card_curation.compose(raw, [data], allow_comparison=False), [data])
        self.assertEqual(card_curation.compose(marker(["table"], ["unknown"]), [data]), [])

    def test_cross_midnight_and_extended_gtfs_clocks(self):
        for arrive in ("06:04", "30:04"):
            train = schedule("Z204", "23:55", arrive)
            train["stops"].insert(2, {"station": "中途", "arrive_time": "23:59", "start_time": "00:04"})
            spec = {"from": "南京南", "to": "上海虹桥", "layout": ["stops", "after", "before"], "before": "30:10"}
            comp = train_comparison.build(spec, [train, schedule("G1", "10:15", "11:24")], "x")
            row = comp["trains"][0]
            self.assertEqual(row["arrival"], 1804)
            self.assertEqual(row["duration"], 369)
            self.assertEqual(row["via"][0]["departure"], 1444)
            self.assertEqual(comp["before"], 1810)
            comp = train_comparison.build(dict(spec, **{"from": "中途"}), [train, batch()["items"][0]], "x")
            self.assertEqual(comp["trains"][0]["boarding_date"], "2026-12-30")

    def test_ticket_action_uses_existing_validated_query(self):
        action = {"kind": "ticket_query", "train": "G9", "date": "2026-12-29",
                  "from_station": "南京南", "to_station": "上海虹桥", "operation": "both"}
        call, = actions.resolve(action)
        self.assertEqual(call["name"], "ticket_query")
        self.assertEqual(call["arguments"]["train"], "G9")
        self.assertEqual(call["arguments"]["operation"], "both")
        self.assertTrue(call["arguments"]["refresh"])

    def test_real_model_language_keeps_filters_and_intermediate_times(self):
        a = schedule("G7", "12:26", "13:37")
        a["stops"].insert(1, {"station": "济南西", "arrive_time": "10:22", "start_time": "10:25"})
        b = schedule("G9", "13:26", "14:35")
        c = schedule("G11", "13:31", "14:39")
        for text in ("我会优先选 G7：12:26 出发、13:37 到上海虹桥。",
                     "按 12:00 以后出发，出发时间滑块先设为 12:00。已设好 **12:00 出发下限**；",
                     "| **G7** | 济南西（10:22 到／10:25 开） | 06:30 | 12:26 |",
                     "G9、G11 更晚，但到达是 14:35 / 14:39。"):
            with self.subTest(text):
                self.assertEqual(output.publish(text, [a, b, c])["answer"], text)
        self.assertTrue(output.publish("G7 今天 11:59 从南京南出发。", [a])["degraded"])


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_inline_stream_replay_and_legacy_client(self):
        async def fake(messages, *_args, **_kw):
            if messages[-1]["role"] == "user":
                yield dict(type="turn", answer="", tool_calls=[{"id": "s", "name": "train_schedule",
                           "arguments": {"trains": ["G1", "G3", "G7"]}}])
            else:
                yield dict(type="turn", answer="🚄选车\n" + marker(["stops", "sort", "table"]) + "\n结论", tool_calls=[])
        async def execute(*args, **kwargs):
            return dict(status="ok", summary="完成", cards=[batch()], observation={"results": []})

        with patch.object(runtime.client, "stream_agent_turn", fake), patch.object(runtime.tools, "execute", execute):
            for caps, kind in [(["train_comparison_v1"], "train_comparison"),
                               (["agent_v2"], "train_schedule_batch"), ([], "train_schedule_batch")]:
                events = [event async for event in runtime.run_stream("对比", client_capabilities=caps)]
                out = [e for e in events if e["type"] in {"answer", "display_result", "done"}]
                self.assertEqual([e["type"] for e in out], ["answer", "display_result", "answer", "done"])
                self.assertEqual(out[1]["card"]["kind"], kind)
                self.assertEqual(out[1]["card"]["answer_offset_utf16"], 5)
                self.assertEqual(out[-1]["display_results"], [out[1]["card"]])
                self.assertEqual(out[-1]["answer"], "🚄选车\n\n结论")


if __name__ == "__main__":
    unittest.main()
