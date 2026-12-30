"""State and cancellation invariants independent of any real model or network."""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch

from app.agent_v2 import runtime
from app.llm import client


def turn(calls=None, answer="完成"):
    return {"type":"turn", "tool_calls":calls or [], "answer":answer,"usage_available":True}


def call(name="train_schedule",args=None,identifier="provider_call"):
    return {"id":identifier,"name":name,"arguments":args or {"train":"G1"}}


def result(card=True):
    return {"status":"ok","summary":"已查询","sources":["source"],
            "cards":[{"kind":"train_schedule","train_code":"G1"}] if card else [],
            "observation":{"data":{"value":1}}}


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_answer_survives_card_choice_and_stream(self):
        from app.dates import railway_today
        async def execute(*args, **kwargs):
            receipt = result()
            receipt['cards'][0].update(status='success', date=railway_today().isoformat(),
                                       time_basis='reference', start_time='08:00', from_station='北京南')
            return receipt

        prose = 'G1 今天图定 08:00 发车。\n\n### 我的建议\n' + '\n'.join(
            f'- 第 {i} 种情况，按约见地点和出站距离安排接驳。' for i in range(40))
        for ids in (['tc_1:0'], []):
            control = '<!--cards:' + json.dumps({'show': ids}) + '-->'
            events = await self.collect([turn([call()]), turn(answer=prose+'\n'+control)], execute=execute)
            self.assertEqual([e['type'] for e in events if e['type'] in ('display_result','answer','done')],
                             ['answer'] + ['display_result'] * len(ids) + ['done'])
            self.assertEqual(''.join(e['delta'] for e in events if e['type']=='answer'), prose)
            self.assertEqual(events[-1]['answer'], prose)
            self.assertFalse(events[-1]['degraded'])

    async def test_multi_card_stream_uses_model_order_and_round_trips_utf16(self):
        async def execute(*args, **kwargs):
            data = result()
            data["cards"].append({"kind": "train_schedule", "train_code": "G2"})
            return data

        raw = ('🚄先看回程。\n<!--cards:{"show":["tc_1:1"]}-->\n'
               '### 去程\n<!--cards:{"show":["tc_1:0"]}-->\n我的建议。')
        events = await self.collect([turn([call()]), turn(answer=raw)], execute=execute)
        stream = [e for e in events if e['type'] in ('answer', 'display_result')]
        self.assertEqual([e['type'] for e in stream], ['answer', 'display_result', 'answer', 'display_result', 'answer'])
        done = events[-1]
        self.assertEqual([c['train_code'] for c in done['display_results']], ['G2', 'G1'])
        self.assertEqual(done['display_results'], [e['card'] for e in stream if 'card' in e])
        text = ''
        for event in stream:
            if 'card' in event:
                self.assertEqual(event['card']['answer_offset_utf16'], len(text.encode('utf-16-le')) // 2)
            else:
                text += event['delta']
        self.assertEqual(text, '🚄先看回程。\n\n### 去程\n\n我的建议。')
        self.assertEqual(done['answer'], text)

    async def test_plain_text_and_card_only_are_complete_replies(self):
        done = (await self.collect([turn([call()]), turn(answer="只写文字。")]))[-1]
        self.assertEqual(done['display_results'], [])
        done = (await self.collect([turn([call()]), turn(answer='<!--cards:{"show":["tc_1:0"]}-->')]))[-1]
        self.assertEqual(done['answer'], '')
        self.assertEqual(done['display_results'][0]['answer_offset_utf16'], 0)
        self.assertIsNone(done['error'])

    async def collect(self, turns, execute=None, **kwargs):
        async def stream(*args,**kw):
            value = turns.pop(0)
            if isinstance(value,Exception):
                raise value
            yield value
        async def tool(*args,**kw):
            return result()
        with patch.object(client,"stream_agent_turn",side_effect=stream), patch.object(runtime.tools,"execute",side_effect=execute or tool):
            return [event async for event in runtime.run_stream("查G1",**kwargs)]

    async def test_chain_and_unique_done(self):
        events = await self.collect([turn([call("train_code_lookup",{"q":"K285"})]),turn([call()]),turn(answer='结果已核实<!--cards:{"show":["tc_1:0","tc_2:0"]}-->')])
        self.assertEqual(sum(e["type"]=="done" for e in events),1)
        self.assertEqual(events[-1]["answer"],"结果已核实")
        self.assertEqual(len(events[-1]["tool_steps"]),2)
        self.assertEqual(len(events[-1]["display_results"]),2)
        self.assertEqual(events[-1]["display_results"][0]["card_id"],"tc_1:0")
        self.assertFalse(any(e.get("delta")=="完成" for e in events))

    async def test_duplicate_guard(self):
        count=0
        async def execute(*args,**kwargs):
            nonlocal count
            count+=1
            return result()
        events=await self.collect([turn([call()]),turn([call()]),turn()],execute=execute)
        self.assertEqual(count,1)
        self.assertEqual(events[-1]["tool_steps"][1]["status"],"error")

    async def test_parallel_completion_order_and_stable_step_order(self):
        gate=asyncio.Event()
        async def execute(name,args,**kw):
            if args["train"]=="G1":
                await gate.wait()
                await asyncio.sleep(0.01)
            else:
                gate.set()
            return result()
        events=await self.collect([turn([call(identifier="one"),call(args={"train":"G2"},identifier="two")]),turn()],execute=execute)
        completed=[e["call_id"] for e in events if e["type"]=="tool_result"]
        self.assertEqual(completed,["tc_2","tc_1"])
        self.assertEqual([e["call_id"] for e in events[-1]["tool_steps"]],["tc_1","tc_2"])

    async def test_failure_keeps_cards(self):
        events=await self.collect([turn([call()]),RuntimeError("secret upstream payload")])
        self.assertEqual(len(events[-1]["display_results"]),1)
        self.assertTrue(events[-1]["error"])
        self.assertNotIn("secret",json.dumps(events))

    async def test_cancel_closes_tools(self):
        started=asyncio.Event(); stopped=asyncio.Event()
        async def execute(*args,**kw):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        async def stream(*args,**kw):
            yield turn([call()])
        with patch.object(client,"stream_agent_turn",side_effect=stream),patch.object(runtime.tools,"execute",side_effect=execute):
            gen=runtime.run_stream("查G1")
            self.assertEqual((await anext(gen))["type"],"tool_call")
            await asyncio.wait_for(started.wait(),1)
            await gen.aclose()
            self.assertTrue(stopped.is_set())

    async def test_timeout_and_no_context_leak(self):
        async def execute(*args,**kw):
            self.assertEqual(client._ACTIVE_PROVIDER.get(),{"model":"test"})
            await asyncio.sleep(10)
        before=client._ACTIVE_PROVIDER.get()
        with patch.object(runtime,"TOTAL_TIMEOUT",0.02):
            events=await self.collect([turn([call()])],execute=execute,llm={"model":"test"})
        self.assertEqual(events[-1]["error_category"],"network")
        self.assertEqual(events[-1]["tool_steps"][0]["status"],"error")
        self.assertEqual(sum(e["type"] == "tool_result" for e in events), 1)
        self.assertEqual(client._ACTIVE_PROVIDER.get(),before)

    async def test_equivalent_dates_and_case_are_deduplicated(self):
        count = 0
        async def execute(*args, **kwargs):
            nonlocal count
            count += 1
            return result()
        from app.dates import railway_today
        events = await self.collect([turn([call(args={"train":"g1","date":"今天"})]),
                                     turn([call(args={"train":"G1","date":railway_today().isoformat(),"include_reference":True})]),
                                     turn()], execute=execute)
        self.assertEqual(count, 1)
        self.assertEqual(events[-1]["tool_steps"][1]["status"], "error")

    async def test_unretrieved_specific_realtime_claim_is_not_published(self):
        events = await self.collect([turn(answer="G1 今日 08:00 发车。")])
        self.assertTrue(events[-1]["degraded"])
        self.assertNotIn("08:00", events[-1]["answer"])
        self.assertNotIn("08:00", "".join(e.get("delta", "") for e in events))
        self.assertEqual(events[-1]["sources"], [])
        self.assertEqual(events[-1]["display_results"], [])

    async def test_direct_action_zero_model_and_block_equivalence(self):
        async def execute(*args,**kw):
            return result()
        with patch.object(runtime.actions,"resolve",return_value=[{"name":"train_schedule","arguments":{"train":"G1"}}]),patch.object(runtime.tools,"execute",side_effect=execute),patch.object(client,"stream_agent_turn",side_effect=AssertionError("model called")):
            done=await runtime.run("按钮",display_action={"kind":"train_schedule"})
        self.assertEqual(done["usage"]["total_tokens"],0)
        self.assertEqual(len(done["display_results"]),1)
        self.assertNotIn("type",done)

    async def test_auth_and_network_categories_do_not_leak_details(self):
        import httpx
        for code in (401, 403, 429):
            upstream = RuntimeError("sensitive upstream body")
            upstream.status_code = code
            outer = client.LLMUnavailable("sanitized")
            outer.__context__ = upstream
            events = await self.collect([outer])
            self.assertEqual(events[-1]["error_category"], "auth" if code in (401, 403) else "upstream")
            self.assertNotIn("sensitive", json.dumps(events))
        outer = client.LLMUnavailable("sanitized")
        outer.__context__ = httpx.ReadTimeout("secret host")
        events = await self.collect([outer])
        self.assertEqual(events[-1]["error_category"], "network")

    def test_compaction_keeps_valid_json_and_marks_truncation(self):
        encoded=runtime._compact({"rows":[{"text":"a"*10000} for _ in range(100)]})
        self.assertLessEqual(len(encoded),24000)
        self.assertTrue(json.loads(encoded)["truncated"])


if __name__=="__main__":
    unittest.main()
