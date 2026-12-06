"""Latency contracts use gates, not timing-sensitive performance assertions."""
import asyncio
import unittest
from unittest.mock import patch, AsyncMock
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.agent_v2 import runtime
from app.api.capability_stream import router


class Interaction(unittest.IsolatedAsyncioTestCase):
    async def test_ack_precedes_silent_model_and_cancel_reaps_it(self):
        started, closed = asyncio.Event(), asyncio.Event()
        async def model(*args, **kwargs):
            try:
                started.set()
                await asyncio.Future()
                yield {}
            finally:
                closed.set()
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            stream = runtime.run_stream('查询', client_capabilities=['interaction_timing_v1'])
            event = await anext(stream)
            self.assertEqual(event['phase'], 'accepted')
            self.assertFalse(started.is_set())
            self.assertEqual((await anext(stream))['phase'], 'planning')
            await started.wait()
            await stream.aclose()
        self.assertTrue(closed.is_set())

    async def test_direct_skips_prompt_and_model_and_reports_real_card_time(self):
        result = {'status': 'ok', 'summary': '已查询', 'cards': [{'kind': 'rail_code_alias'}], 'observation': {}}
        with patch.object(runtime.prompt, 'build', side_effect=AssertionError('unneeded prompt')), \
             patch.object(runtime.client, 'stream_agent_turn', side_effect=AssertionError('model called')), \
             patch.object(runtime.tools, 'execute', AsyncMock(return_value=result)):
            events = [e async for e in runtime.run_stream('查号', display_action={'tool':'train_code_lookup','arguments':{'q':'K285'}}, client_capabilities=['interaction_timing_v1'])]
        done = events[-1]
        self.assertEqual(events[0]['phase'], 'accepted')
        self.assertEqual(sum(e['type'] == 'done' for e in events), 1)
        self.assertLessEqual(done['timings']['first_tool_ms'], done['timings']['first_card_ms'])
        self.assertLessEqual(done['timings']['first_card_ms'], done['timings']['total_ms'])
        self.assertEqual(done['usage']['total_tokens'], 0)

    async def test_missing_cards_are_not_reported_as_fast_cards(self):
        async def model(*args, **kwargs):
            yield {'type':'turn','answer':'你好','tool_calls':[],'usage_available':True}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            result = await runtime.run('你好')
        self.assertNotIn('first_card_ms', result['timings'])
        self.assertNotIn('accepted_ms', result['timings'])
        self.assertIn('first_answer_ms', result['timings'])


class StreamAPI(unittest.TestCase):
    def test_real_mount_zero_model_contract_and_validation(self):
        app=FastAPI();app.include_router(router,prefix='/api')
        with TestClient(app) as client, patch.object(runtime.client, 'stream_agent_turn', side_effect=AssertionError('model called')):
            response=client.post('/api/capabilities/train_code_lookup/stream',json={'q':'K285'})
            invalid=client.post('/api/capabilities/raillog_confirm/stream',json={})
            private=client.post('/api/capabilities/raillog_query/stream',json={})
        self.assertEqual(response.status_code,200)
        self.assertIn('text/event-stream',response.headers['content-type'])
        self.assertIn('"phase": "accepted"',response.text)
        self.assertIn('"type": "display_result"',response.text)
        self.assertIn('"timings":',response.text)
        self.assertEqual(invalid.status_code,422)
        self.assertEqual(private.status_code,403)


if __name__=='__main__':unittest.main()
