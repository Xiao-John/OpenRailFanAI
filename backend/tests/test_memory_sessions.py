"""Search/read original sessions through the real tool loop and local API."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from starlette.datastructures import URL
from app.api import chat, memory_v2 as api
from app.agent_v2 import runtime
from app.memory_v2 import store, sessions, capabilities
from app.models import ChatRequest


class Request:
    client = SimpleNamespace(host='127.0.0.1')
    url = URL('http://localhost/api/chat')
    headers = {}


class MemorySessions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.json'
        self.store = store.Store(Path(self.tmp.name) / 'memory.db')
        self.store.set_settings(enabled=True, cross_session_enabled=True)
        for target in (api, store, capabilities):
            self.enterContext(patch.object(target, 'get_store', return_value=self.store))
        self.enterContext(patch.object(sessions, 'state_path', return_value=self.path))
        self.enterContext(patch.dict('os.environ', {'APP_VARIANT': 'main', 'LLM_MOCK': 'true'}))
        self.original = '我上次提到北京南的靠窗座位。'
        self.rows = [{'id': 'old-session', 'title': '北京南出行', 'createdAt': 10, 'updatedAt': 20,
                      'messages': [{'id': 'user-1', 'role': 'user', 'content': self.original},
                                   {'id': 'reply-1', 'role': 'assistant', 'content': '当时的建议', 'meta': {'thinking': 'HIDDEN_THINKING', 'api_key': 'HIDDEN_KEY'}}]},
                     {'id': 'current', 'title': '当前会话', 'messages': [{'role': 'user', 'content': '北京南'}]}]
        self.write()

    def write(self):
        self.path.write_text(json.dumps({'railfan_conversations_v1': json.dumps(self.rows, ensure_ascii=False), 'railfan_llm_v1': 'HIDDEN_PROVIDER_SECRET'}, ensure_ascii=False))

    def test_search_reads_original_text_and_excludes_current_session(self):
        data, _ = sessions.search('北京南', current_session='current')
        self.assertEqual([r['session_id'] for r in data['sessions']], ['old-session'])
        data, _ = sessions.read('old-session')
        self.assertEqual(data['messages'][0]['content'], self.original)
        self.assertNotIn('HIDDEN_', json.dumps(data))
        self.rows = [self.rows[1]]; self.write()
        with self.assertRaises(KeyError): sessions.read('old-session')

    def test_long_message_pages_can_reconstruct_the_original(self):
        original = '很长的原文。' * 2000
        self.rows[0]['messages'] = [{'id': 'large', 'role': 'user', 'content': original}]; self.write()
        offset, position, pieces = 0, 0, []
        for _ in range(100):
            data, _ = sessions.read('old-session', offset=offset, char_offset=position, char_budget=500)
            self.assertTrue(data['messages'])
            pieces.extend(r['content'] for r in data['messages'])
            if not data['truncated']: break
            offset, position = data['next_offset'], data['next_char_offset']
        self.assertEqual(''.join(pieces), original)

    async def test_local_api_and_master_gate(self):
        app = FastAPI(); app.include_router(api.router, prefix='/api')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('127.0.0.1', 1)), base_url='http://local') as client:
            response = await client.post('/api/memory/v2/sessions/search', json={'query': '北京南', 'current_session': 'current'})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual((await client.get('/api/memory/v2/sessions/old-session')).json()['messages'][0]['content'], self.original)
            self.assertEqual((await client.get('/api/memory/v2/sessions/old-session', headers={'Origin': 'https://elsewhere.invalid'})).status_code, 403)
            self.store.set_enabled(False)
            self.assertEqual((await client.get('/api/memory/v2/sessions/old-session')).status_code, 409)
            self.assertTrue(self.store.settings()['cross_session_enabled'])

    async def test_agent_searches_then_reads_original_session(self):
        calls = []
        async def model(messages, schemas, **kwargs):
            calls.append((messages, schemas))
            if len(calls) == 1:
                tool = {'id': 's', 'name': 'memory_session_search', 'arguments': {'query': '北京南'}}
            elif len(calls) == 2:
                self.assertIn('old-session', messages[-1]['content'])
                tool = {'id': 'r', 'name': 'memory_session_read', 'arguments': {'session_id': 'old-session'}}
            else:
                self.assertIn(self.original, messages[-1]['content'])
                yield {'type': 'turn', 'tool_calls': [], 'answer': '此前对话提到了北京南与靠窗座位。', 'usage_available': True}
                return
            yield {'type': 'turn', 'tool_calls': [tool], 'answer': '', 'usage_available': True}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            result = await chat.chat(ChatRequest(message='以前聊过北京南吗', session_id='current', memory_mode='local'), Request())
        self.assertIsNone(result['error'])
        self.assertEqual(result['memory_context']['session_refs'], ['old-session'])
        self.assertEqual(len(calls), 3)

    async def test_off_or_cross_disabled_omits_tools(self):
        observed = []
        async def model(messages, schemas, **kwargs):
            observed.extend(s['function']['name'] for s in schemas)
            yield {'type': 'turn', 'tool_calls': [], 'answer': '好的。', 'usage_available': True}
        for mode, enabled in (('off', True), ('local', False)):
            self.store.set_settings(cross_session_enabled=enabled)
            observed.clear()
            with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
                await chat.chat(ChatRequest(message='北京南', session_id='current', memory_mode=mode), Request())
            self.assertNotIn('memory_session_search', observed)
            self.assertNotIn('memory_session_read', observed)

    async def test_completed_chat_enqueues_one_durable_source_for_regeneration(self):
        self.store.set_settings(advanced_enabled=True)
        async def model(*args, **kwargs):
            yield {'type': 'turn', 'tool_calls': [], 'answer': '这次会按偏好考虑。', 'usage_available': True}
        request = ChatRequest(message='我通常喜欢靠窗座位', session_id='current', memory_mode='local', memory_source_id='stable-user-message')
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            for _ in range(2):
                result = await chat.chat(request, Request())
                self.assertIsNone(result['error'])
        self.assertEqual(self.store.auto_status()['counts'].get('pending'), 1)
        self.assertEqual(self.store.list_records()['records'], [])

    async def test_deleted_session_in_flight_stops_old_result(self):
        count = 0
        async def model(messages, schemas, **kwargs):
            nonlocal count
            count += 1
            if count == 1:
                yield {'type': 'turn', 'tool_calls': [{'id': 'r', 'name': 'memory_session_read', 'arguments': {'session_id': 'old-session'}}], 'answer': '', 'usage_available': True}
            else:
                self.rows = []; self.write()
                yield {'type': 'turn', 'tool_calls': [], 'answer': 'OLD_PRIVATE_RESULT', 'usage_available': True}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            result = await chat.chat(ChatRequest(message='查原对话', session_id='current', memory_mode='local'), Request())
        self.assertNotIn('OLD_PRIVATE_RESULT', result['answer'])
        self.assertTrue(result['memory_context']['stale'])


if __name__ == '__main__': unittest.main()
