"""Profile isolation, per-turn identity, and packaged prompt wiring."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request
from app.api import chat
from app.api.prompt_manifest import router as manifest_router
from app.assistant_profile import context
from app.assistant_profile.store import Store
from app.agent_v2 import runtime, tools
from app.models import ChatRequest
from app.prompts import load_text, manifest


def request(host='127.0.0.1'):
    return Request({'type':'http','method':'POST','scheme':'http','path':'/api/chat',
                    'server':('local',80),'client':(host,1234),'headers':[(b'host',b'local')]})


class AssistantRuntime(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        self.store=Store(Path(directory.name)/'profile.db')
        self.store.set_name('小芃',0,True)
        patcher=patch.object(context,'get_store',return_value=self.store)
        patcher.start();self.addCleanup(patcher.stop)

    async def test_local_and_remote_requests_have_isolated_identity(self):
        async def model(messages, schemas, **kwargs):
            await asyncio.sleep(0)
            yield {'type':'turn','tool_calls':[],'answer':'已收到','usage_available':True}
        with patch.object(runtime.client,'stream_agent_turn',side_effect=model):
            local,remote=await asyncio.gather(chat.chat(ChatRequest(message='你好'),request()),
                                            chat.chat(ChatRequest(message='你好'),request('192.0.2.1')))
        self.assertEqual(local['assistant']['name'],'小芃')
        self.assertEqual(remote['assistant']['name'],'叶芃')
        self.assertEqual((await context.snapshot())['name'],'叶芃')

    async def test_prompt_uses_turn_snapshot_even_if_renamed_during_generation(self):
        async def model(messages, schemas, **kwargs):
            self.assertIn('"name": "小芃"',messages[0]['content'])
            self.assertNotIn('avatar',messages[0]['content'])
            self.store.set_name('新名字',1,True)
            yield {'type':'turn','tool_calls':[],'answer':'收到','usage_available':True}
        with patch.object(runtime.client,'stream_agent_turn',side_effect=model):
            result=await chat.chat(ChatRequest(message='你好'),request())
        self.assertEqual(result['assistant']['name'],'小芃')
        self.assertEqual(result['assistant']['revision'],1)
        self.assertEqual(self.store.get()['name'],'新名字')

    async def test_profile_event_matches_done_and_direct_call_is_zero_model(self):
        with context.profile_scope(True), patch.object(runtime.client,'stream_agent_turn',side_effect=AssertionError('model called')):
            events=[e async for e in runtime.run_stream('查询车次',display_action={'tool':'train_code_lookup','arguments':{'q':'K285'}},client_capabilities=['assistant_profile_v1'])]
        profile=next(e['profile'] for e in events if e['type']=='assistant_profile')
        self.assertEqual(profile,events[-1]['assistant'])
        self.assertEqual(profile['name'],'小芃')
        self.assertEqual(events[-1]['usage']['total_tokens'],0)

    async def test_unexpected_stream_failure_retains_internal_profile_without_capability(self):
        from types import SimpleNamespace
        async def broken(*args, **kwargs):
            await context.snapshot()
            self.store.set_name('下一轮名字', 1, True)
            yield {'type':'answer','delta':'部分结果'}
            raise RuntimeError('private failure')
        req=request()
        async def connected(): return False
        req.is_disconnected=connected
        with patch.object(chat,'_runtime',return_value=SimpleNamespace(run_stream=broken)):
            response=await chat.chat_stream(ChatRequest(message='查询'),req)
            events=[json.loads(part.removeprefix('data: ').strip()) async for part in response.body_iterator]
        self.assertEqual(events[-1]['assistant']['name'],'小芃')
        self.assertEqual(sum(e['type']=='done' for e in events),1)
        self.assertNotIn('private failure',json.dumps(events))

    def test_tools_and_auxiliary_prompts_come_from_packaged_resources(self):
        from app.agent import SYSTEM_PROMPT
        from app.api.memory_summary import SYSTEM
        self.assertEqual(SYSTEM_PROMPT,load_text('auxiliary/documents.md'))
        self.assertEqual(SYSTEM,load_text('auxiliary/memory_summary.md'))
        catalog=json.loads(load_text('tools/catalog.json'))
        schemas=tools.schemas()
        self.assertEqual(set(catalog),{s['function']['name'] for s in schemas})
        for schema in schemas:
            f=schema['function'];self.assertEqual(f['description'],catalog[f['name']])

    def test_manifest_endpoint_is_local_only_and_has_no_personal_values(self):
        app=FastAPI();app.include_router(manifest_router,prefix='/api')
        with TestClient(app,client=('127.0.0.1',1234)) as client:
            response=client.get('/api/assistant/prompt-manifest')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),manifest())
        self.assertNotIn('小芃',response.text)
        with TestClient(app,client=('192.0.2.1',1234)) as client:
            self.assertEqual(client.get('/api/assistant/prompt-manifest').status_code,403)


if __name__=='__main__':unittest.main()
