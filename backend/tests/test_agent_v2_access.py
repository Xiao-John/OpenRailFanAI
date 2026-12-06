"""Local data authority follows the HTTP request, never model/snapshot content."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from starlette.requests import Request

from app.api import chat
from app.agent_v2 import runtime, tools, output
from app.agent_v2.access import local_capabilities, permitted
from app.models import ChatRequest


def request(host='127.0.0.1', origin='http://local', site='same-origin'):
    return Request({'type': 'http', 'method': 'POST', 'scheme': 'http', 'path': '/chat',
                    'server': ('local', 80), 'client': (host, 1234),
                    'headers': [(b'host', b'local'), (b'origin', origin.encode()),
                                (b'sec-fetch-site', site.encode())]})


class Access(unittest.IsolatedAsyncioTestCase):
    async def test_request_authority_isolated_and_remote_chat_works(self):
        async def run(*args, **kwargs):
            await asyncio.sleep(0)
            return {'local': permitted('raillog_query'), 'ordinary': permitted('station_screen')}
        req = ChatRequest(message='读运转本', session_id='claimed-local',
                          ui_context={'source_page': 'raillog', 'payload': {'local': True}})
        with patch.object(chat, '_runtime', return_value=SimpleNamespace(run=run)):
            results = await asyncio.gather(*(chat.chat(req, r) for r in [
                request(), request('192.0.2.1'), request(origin='http://evil'),
                request(site='cross-site'), None]))
        self.assertEqual([r['local'] for r in results], [True, False, False, False, False])
        self.assertTrue(all(r['ordinary'] for r in results))
        self.assertFalse(permitted('raillog_query'))

    async def test_stream_inherits_permission(self):
        class StreamRequest:
            client = None
            async def is_disconnected(self): return False
        async def stream(*args, **kwargs):
            yield {'type': 'done', 'allowed': permitted('raillog_query')}
        with patch.object(chat, '_runtime', return_value=SimpleNamespace(run_stream=stream)):
            response = await chat.chat_stream(ChatRequest(message='读记录'), StreamRequest())
            events = [json.loads(x.removeprefix('data: ')) async for x in response.body_iterator]
        self.assertFalse(events[0]['allowed'])

    async def test_hard_gate_model_or_action_calls(self):
        raw = [{'id': 'x', 'name': 'raillog_query', 'arguments': {}}]
        execute = AsyncMock(return_value={'status': 'ok', 'cards': [], 'observation': {}})
        with patch.object(tools, 'execute', execute):
            for allowed in (False, True):
                with local_capabilities(allowed):
                    events = [e async for e in runtime._batch(raw, set(), [], [], [], '')]
                self.assertEqual(any(e.get('status') == 'error' for e in events), not allowed)
        self.assertEqual(execute.await_count, 1)

    async def test_runtime_filters_schemas_per_request(self):
        from app.llm import client
        async def stream(messages, schemas, **kwargs):
            names = {item['function']['name'] for item in schemas}
            self.assertEqual('raillog_query' in names, permitted('raillog_query'))
            self.assertIn('station_screen', names)
            yield {'type': 'turn', 'tool_calls': [], 'answer': '可以继续提问', 'usage_available': True}
        with patch.object(client, 'stream_agent_turn', side_effect=stream):
            for allowed in (False, True):
                with local_capabilities(allowed):
                    result = await runtime.run('查询帮助')
                self.assertIsNone(result.get('error'))

    def test_nullable_schema_is_explicit(self):
        self.assertIsNone(tools._check(None, {'type': ['string', 'number', 'null']}, 'mileage'))
        for value in (None, True, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                tools._check(value, {'type': 'number'}, 'mileage')

    def test_new_cards_survive_receipt_fallback(self):
        for kind in ('raillog_summary', 'raillog_draft', 'ocr_extract', 'transfer_plan', 'spotting_window'):
            cards = [{'kind': kind, 'status': 'success', 'data': {}}]
            value = output.publish('G1今天08:00发车。', cards)
            self.assertTrue(value['degraded'])
            self.assertIn('卡片', value['answer'])
            self.assertNotIn('尚未取得', value['answer'])
            self.assertEqual(cards[0]['kind'], kind)


if __name__ == '__main__': unittest.main()
