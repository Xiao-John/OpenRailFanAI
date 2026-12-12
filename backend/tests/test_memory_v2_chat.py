"""Local-memory request authorization, isolation and in-flight invalidation."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError
from starlette.datastructures import URL
from app.api import chat
from app.agent_v2 import runtime
from app.memory_v2 import store, capabilities
from app.models import ChatRequest


class Request:
    def __init__(self, host='127.0.0.1'):
        self.client = SimpleNamespace(host=host)
        self.url = URL('http://localhost/api/chat')
        self.headers = {}

    async def is_disconnected(self):
        return False


class MemoryChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = store.Store(Path(self.tmp.name)/'memory.db')
        self.store.set_enabled(True)
        self.enterContext(patch.object(store, 'get_store', return_value=self.store))
        self.enterContext(patch.object(capabilities, 'get_store', return_value=self.store))
        self.enterContext(patch.dict('os.environ', {'APP_VARIANT': 'main'}))
        self.observed = []

    def save(self, text='北京南 PERSONAL_PRIVATE', **fields):
        draft = self.store.propose('one', fields={'text': text, **fields})
        return self.store.confirm('one', draft['draft_id'], True)['record']

    async def model(self, messages, schemas, **kwargs):
        self.observed.append((messages, schemas))
        yield {'type': 'turn', 'tool_calls': [], 'answer': '可以继续说明你的偏好。', 'usage_available': True}

    async def run_chat(self, **kwargs):
        req = ChatRequest(message=kwargs.pop('message', '北京南'), session_id=kwargs.pop('session_id', 'one'), **kwargs)
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=self.model):
            return await chat.chat(req, Request())

    async def test_local_injection_and_schema_only_when_enabled(self):
        saved = self.save()
        result = await self.run_chat(memory_mode='local')
        self.assertIn('PERSONAL_PRIVATE', json.dumps(self.observed[0][0]))
        self.assertTrue(any(s['function']['name'] == 'memory_search' for s in self.observed[0][1]))
        self.assertEqual(result['memory_context']['refs'][0]['id'], saved['id'])
        self.store.set_enabled(False)
        self.observed.clear()
        result = await self.run_chat(memory_mode='local')
        self.assertNotIn('PERSONAL_PRIVATE', json.dumps(self.observed[0][0]))
        self.assertFalse(any(s['function']['name'].startswith('memory_') for s in self.observed[0][1]))
        self.assertFalse(result['memory_context']['enabled'])

    async def test_off_does_not_read_store_or_offer_memory_tools(self):
        self.save()
        with patch.object(store, 'get_store', side_effect=AssertionError('off accessed memory')):
            result = await self.run_chat(memory_mode='off')
        self.assertEqual(result['memory_context']['mode'], 'off')
        self.assertNotIn('PERSONAL_PRIVATE', json.dumps(self.observed[0][0]))
        self.assertFalse(any(s['function']['name'].startswith('memory_') for s in self.observed[0][1]))

    async def test_local_guard_rejects_invalid_source_and_session_before_streaming(self):
        from fastapi import FastAPI
        import httpx
        app = FastAPI(); app.include_router(chat.router, prefix='/api')
        transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 1), raise_app_exceptions=False)
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=AssertionError('invalid guard called model')):
            async with httpx.AsyncClient(transport=transport, base_url='http://localhost') as client:
                for endpoint in ('/api/chat', '/api/chat/stream'):
                    for fields in ({'session_id': 'valid', 'memory_source_id': '   '},
                                   {'session_id': 'valid', 'memory_source_id': 'source\ninvalid'},
                                   {'session_id': '   ', 'memory_source_id': 'source'},
                                   {'session_id': 's' * 129, 'memory_source_id': 'source'}):
                        with self.subTest(endpoint=endpoint, fields=fields):
                            response = await client.post(endpoint, json={'message': '个人偏好', 'memory_mode': 'local', **fields})
                            self.assertEqual(response.status_code, 422, response.text)
                            self.assertIn('有效会话标识', response.json()['detail'])
                            self.assertNotIn('text/event-stream', response.headers.get('content-type', ''))

    async def test_valid_source_guard_is_captured_for_local_request_only(self):
        req = ChatRequest(message='偏好', memory_mode='local', session_id='valid', memory_source_id='source')
        with patch.object(self.store, 'source_guard', wraps=self.store.source_guard) as capture:
            self.assertEqual(await chat._capture_memory_guard(req, Request()), {'generation': 0, 'epoch': 0})
            capture.assert_called_once_with('valid', 'source')
        with patch.object(store, 'get_store', side_effect=AssertionError('off read store')):
            self.assertIsNone(await chat._capture_memory_guard(ChatRequest(message='偏好', memory_mode='off',
                session_id='   ', memory_source_id='   '), Request()))

    async def test_edited_message_while_model_waits_cannot_enqueue_late_memory(self):
        from app.memory_v2 import automatic
        self.store.set_settings(advanced_enabled=True)
        req = ChatRequest(message='我通常喜欢靠窗座位', session_id='one', memory_mode='local', memory_source_id='edited-message')
        async def model(messages, schemas, **kwargs):
            with self.store.connection() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM memory_jobs').fetchone()[0], 0)
            self.store.retract_sources('one', ['edited-message'])
            yield {'type': 'turn', 'tool_calls': [], 'answer': '旧请求结束', 'usage_available': True}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model), patch.object(automatic, 'wake'):
            result = await chat.chat(req, Request())
        self.assertTrue(result['memory_context']['stale'])
        self.assertIsNone(self.store.claim_auto())
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=self.model), patch.object(automatic, 'wake'):
            current = await chat.chat(req, Request())
        self.assertIsNone(current['error'])
        self.assertEqual(self.store.claim_auto()['source_id'], 'edited-message')

    async def test_sse_captures_source_guard_once_before_first_iteration(self):
        from app.memory_v2 import automatic
        self.store.set_settings(advanced_enabled=True)
        req = ChatRequest(message='我通常喜欢靠窗座位', session_id='one', memory_mode='local', memory_source_id='delayed-sse')
        with patch.object(self.store, 'source_guard', wraps=self.store.source_guard) as capture, \
             patch.object(runtime.client, 'stream_agent_turn', side_effect=AssertionError('stale source started model')), \
             patch.object(automatic, 'wake'):
            response = await chat.chat_stream(req, Request())
            self.store.retract_sources('one', ['delayed-sse'])
            events = [json.loads(part.removeprefix('data: ').strip()) async for part in response.body_iterator]
        self.assertEqual(capture.call_count, 1)
        done = next(event for event in events if event['type'] == 'done')
        self.assertTrue(done['memory_context']['stale'])
        self.assertIsNone(self.store.claim_auto())

    async def test_deleting_session_fences_delayed_sse_without_stopping_other_conversations(self):
        from app.memory_v2 import automatic
        self.store.set_settings(advanced_enabled=True)
        request = {'message': '我通常喜欢靠窗座位', 'memory_mode': 'local', 'memory_source_id': 'not-yet-enqueued'}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=self.model), patch.object(automatic, 'wake'):
            deleted = await chat.chat_stream(ChatRequest(session_id='one', **request), Request())
            other = await chat.chat_stream(ChatRequest(session_id='two', **request), Request())
            self.store.retract_sources('one', all_sources=True, operation_id='clear')
            for response, stale in ((deleted, True), (other, False)):
                events = [json.loads(part.removeprefix('data: ').strip()) async for part in response.body_iterator]
                done = next(event for event in events if event['type'] == 'done')
                self.assertEqual(done['memory_context']['stale'], stale)
        self.assertEqual(len(self.observed), 1)
        self.assertEqual(self.store.claim_auto()['session_id'], 'two')
        self.assertIsNone(self.store.claim_auto())

    async def test_sse_off_and_remote_requests_do_not_capture_local_source_guards(self):
        with patch.object(store, 'get_store', side_effect=AssertionError('unauthorized memory access')), \
             patch.object(runtime.client, 'stream_agent_turn', side_effect=self.model):
            response = await chat.chat_stream(ChatRequest(message='你好', memory_mode='off'), Request())
            events = [json.loads(part.removeprefix('data: ').strip()) async for part in response.body_iterator]
            self.assertEqual(next(event for event in events if event['type'] == 'done')['memory_context']['mode'], 'off')
            for endpoint in (chat.chat, chat.chat_stream):
                with self.assertRaises(HTTPException):
                    await endpoint(ChatRequest(message='你好', memory_mode='local', session_id='one'), Request('192.0.2.1'))

    async def test_no_match_exclusion_and_session_isolation(self):
        saved = self.save(scope='session', session_id='one')
        for kwargs in ({'message': '深圳机场'}, {'memory_exclude_ids': [saved['id']]}, {'session_id': 'two'}):
            self.observed.clear()
            result = await self.run_chat(memory_mode='local', **kwargs)
            self.assertEqual(result['memory_context']['refs'], [])
            self.assertNotIn('PERSONAL_PRIVATE', json.dumps(self.observed[0][0]))

    async def test_remote_local_mode_rejected_before_model(self):
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=AssertionError('remote model started')):
            for endpoint in (chat.chat, chat.chat_stream):
                with self.assertRaises(HTTPException) as error:
                    await endpoint(ChatRequest(message='北京南', memory_mode='local'), Request('192.0.2.1'))
                self.assertEqual(error.exception.status_code, 403)

    def test_old_memory_field_rejected(self):
        with self.assertRaises(ValidationError):
            ChatRequest(message='hello', personal_memory=['client supplied text'])
        with self.assertRaises(ValidationError):
            ChatRequest(message='hello', memory_mode='legacy')

    async def test_clear_during_model_blocks_final_answer(self):
        self.save()
        async def model(messages, schemas, **kwargs):
            self.assertIn('PERSONAL_PRIVATE', json.dumps(messages))
            self.store.clear(True)
            yield {'type': 'turn', 'tool_calls': [], 'answer': 'PERSONAL_PRIVATE', 'usage_available': True}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            result = await chat.chat(ChatRequest(message='北京南', memory_mode='local', session_id='one'), Request())
        self.assertNotIn('PERSONAL_PRIVATE', result['answer'])
        self.assertTrue(result['memory_context']['stale'])
        self.assertIsNotNone(result['error'])

    async def test_clear_during_model_blocks_thinking_publication(self):
        self.save()
        async def model(messages, schemas, **kwargs):
            self.store.clear(True)
            yield {'type': 'thinking', 'delta': 'PERSONAL_PRIVATE'}
            yield {'type': 'turn', 'tool_calls': [], 'answer': 'PERSONAL_PRIVATE', 'usage_available': True}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            response = await chat.chat_stream(ChatRequest(message='北京南', memory_mode='local', session_id='one'), Request())
            events = [json.loads(part.removeprefix('data: ').strip()) async for part in response.body_iterator]
        self.assertNotIn('PERSONAL_PRIVATE', json.dumps(events))

    async def test_direct_memory_search_has_no_model_and_honors_exclusions(self):
        saved = self.save()
        req = ChatRequest(message='北京南', memory_mode='local', session_id='one', memory_exclude_ids=[saved['id']],
                          display_action={'tool': 'memory_search', 'arguments': {'query': '北京南'}})
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=AssertionError('direct action called model')):
            result = await chat.chat(req, Request())
        self.assertIsNone(result['error'])
        self.assertNotIn('PERSONAL_PRIVATE', json.dumps(result))

    async def test_tool_result_cleared_before_publication_is_discarded(self):
        self.save()
        retrieve = self.store.retrieve
        def read_then_clear(*args, **kwargs):
            result = retrieve(*args, **kwargs)
            self.store.clear(True)
            return result
        req = ChatRequest(message='北京南', memory_mode='local', session_id='one',
                          display_action={'tool': 'memory_search', 'arguments': {'query': '北京南'}})
        with patch.object(self.store, 'retrieve', side_effect=read_then_clear), patch.object(runtime.client, 'stream_agent_turn', side_effect=AssertionError('direct action called model')):
            result = await chat.chat(req, Request())
        self.assertNotIn('PERSONAL_PRIVATE', json.dumps(result))

    async def test_natural_expiry_during_model_blocks_publication(self):
        import asyncio
        from datetime import datetime, timezone, timedelta
        expires = datetime.now(timezone.utc) + timedelta(seconds=.5)
        self.save(expires_at=expires.isoformat())
        async def model(messages, schemas, **kwargs):
            self.assertIn('PERSONAL_PRIVATE', json.dumps(messages))
            await asyncio.sleep(.6)
            yield {'type': 'turn', 'tool_calls': [], 'answer': 'PERSONAL_PRIVATE', 'usage_available': True}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            result = await chat.chat(ChatRequest(message='北京南', memory_mode='local', session_id='one'), Request())
        self.assertNotIn('PERSONAL_PRIVATE', result['answer'])

    async def test_missing_request_is_denied_for_local_memory(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as error:
            await chat.chat(ChatRequest(message='北京南', memory_mode='local'))
        self.assertEqual(error.exception.status_code, 403)

    async def test_tool_selected_memory_adds_context_receipt(self):
        saved = self.save()
        rounds = 0
        async def model(messages, schemas, **kwargs):
            nonlocal rounds
            rounds += 1
            if rounds == 1:
                yield {'type':'turn','tool_calls':[{'id':'m','name':'memory_search','arguments':{'query':'北京南'}}],'answer':'','usage_available':True}
            else:
                yield {'type':'turn','tool_calls':[],'answer':'已参考偏好','usage_available':True}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            result = await chat.chat(ChatRequest(message='回顾个人兴趣', memory_mode='local',session_id='one'), Request())
        self.assertEqual([r['id'] for r in result['memory_context']['refs']], [saved['id']])

    async def test_invalidated_snapshot_cannot_become_current_again(self):
        from app.memory_v2 import context
        self.save()
        with context.memory_request('北京南', 'one'):
            await context.prepare()
            self.store.clear(True)
            self.assertFalse(await context.still_current())
            self.assertFalse(await context.still_current())

    async def test_unrelated_automatic_insert_does_not_abort_an_answer(self):
        self.store.set_settings(advanced_enabled=True)
        self.store.enqueue_auto('previous', 'source', '我通常喜欢靠窗座位')
        job = self.store.claim_auto()
        async def model(messages, schemas, **kwargs):
            self.store.apply_auto(job['id'], job['lease'], [{'kind': 'preference', 'text': '用户喜欢靠窗',
                'evidence': '我通常喜欢靠窗座位', 'semantic_key': 'travel.seat.preference'}])
            yield {'type': 'turn', 'tool_calls': [], 'answer': '当前问题的正常回答。', 'usage_available': True}
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=model):
            result = await chat.chat(ChatRequest(message='介绍铁路摄影', memory_mode='local', session_id='one'), Request())
        self.assertIsNone(result['error'])
        self.assertFalse(result['memory_context']['stale'])
        self.assertEqual(result['answer'], '当前问题的正常回答。')

    async def test_only_revisions_of_disclosed_records_invalidate_the_context(self):
        from app.memory_v2 import context
        selected = self.save('北京南的拍车偏好')
        unrelated = self.save('广州的旅行计划')
        with context.memory_request('北京南', 'one'):
            await context.prepare()
            update = self.store.propose('one', 'update', unrelated['id'], {'text': '深圳的旅行偏好'}, unrelated['revision'])
            self.store.confirm('one', update['draft_id'], True)
            self.assertTrue(await context.still_current())
            update = self.store.propose('one', 'update', selected['id'], {'text': '北京南的新偏好'}, selected['revision'])
            self.store.confirm('one', update['draft_id'], True)
            self.assertFalse(await context.still_current())

    async def test_clear_with_empty_retrieval_and_off_on_cycle_revoke_requests(self):
        from app.memory_v2 import context
        with context.memory_request('没有命中', 'one'):
            await context.prepare()
            self.store.clear(True)
            self.assertFalse(await context.still_current())
        with context.memory_request('没有命中', 'one'):
            await context.prepare()
            self.store.set_enabled(False)
            self.store.set_enabled(True)
            self.assertFalse(await context.still_current())

    async def test_delete_of_disclosed_record_invalidates_its_context(self):
        from app.memory_v2 import context
        selected = self.save('北京南偏好')
        with context.memory_request('北京南', 'one'):
            await context.prepare()
            deletion = self.store.propose('one', 'delete', selected['id'], expected_revision=selected['revision'])
            self.store.confirm('one', deletion['draft_id'], True)
            self.assertFalse(await context.still_current())

    async def test_excluded_memory_cannot_be_read_via_archive_proposal(self):
        saved = self.save()
        req = ChatRequest(message='归档这条记忆', memory_mode='local', session_id='one',
                          memory_exclude_ids=[saved['id']], display_action={'tool': 'memory_propose',
                          'arguments': {'operation': 'archive', 'record_id': saved['id'], 'expected_revision': saved['revision']}})
        with patch.object(runtime.client, 'stream_agent_turn', side_effect=AssertionError('direct action called model')):
            result = await chat.chat(req, Request())
        self.assertNotIn('PERSONAL_PRIVATE', json.dumps(result))


if __name__ == '__main__':
    unittest.main()
