"""Personality runtime integration: local scope, snapshots, events and errors."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from starlette.requests import Request
from app.api import chat
from app.agent_v2 import runtime, prompt
from app.assistant_profile import context as profile_context
from app.assistant_profile.store import Store as ProfileStore
from app.assistant_personality import context
from app.assistant_personality.store import Store, default_snapshot
from app.models import ChatRequest


def request():
    req=Request({'type':'http','method':'POST','scheme':'http','path':'/api/chat/stream',
                 'server':('local',80),'client':('127.0.0.1',1234),'headers':[(b'host',b'local')]})
    async def connected():return False
    req.is_disconnected=connected
    return req


def metadata(document):
    return {key:document[key] for key in ('revision','sha256','is_default')}


class PersonalityRuntime(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'personality.db')
        self.first=self.store.save('# PRIVATE_STYLE\n\n每句先说你好。',0,True)
        self.profile=ProfileStore(Path(tmp.name)/'profile.db')
        self.profile.set_name('小芃',0,True)
        for p in (patch.object(context,'get_store',return_value=self.store),
                  patch.object(profile_context,'get_store',return_value=self.profile)):
            p.start();self.addCleanup(p.stop)
        self.app=FastAPI();self.app.include_router(chat.router,prefix='/api')

    async def test_http_local_remote_and_cross_origin_choose_distinct_personality(self):
        seen=[]
        async def model(messages, schemas, **kwargs):
            seen.append(messages[0]['content'])
            await asyncio.sleep(0)
            yield {'type':'turn','tool_calls':[],'answer':'收到','usage_available':True}
        async def call(host,headers=None):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app,client=(host,1234)),base_url='http://local') as c:
                response=await c.post('/api/chat',json={'message':'你好'},headers=headers)
                self.assertEqual(response.status_code,200)
                return response.json()
        with patch.object(runtime.client,'stream_agent_turn',side_effect=model):
            local,remote,cross=await asyncio.gather(call('127.0.0.1'),call('192.0.2.1'),
                                                   call('127.0.0.1',{'origin':'https://other.example'}))
        self.assertEqual(local['personality'],metadata(self.first))
        self.assertEqual(remote['personality'],metadata(default_snapshot()))
        self.assertEqual(cross['personality'],metadata(default_snapshot()))
        self.assertEqual(sum('PRIVATE_STYLE' in system for system in seen),1)
        self.assertEqual(local['assistant']['name'],'小芃')
        self.assertEqual(remote['assistant']['name'],'叶芃')
        self.assertNotIn('PRIVATE_STYLE',json.dumps([local,remote,cross]))

    async def test_fixed_personality_across_model_and_tool_rounds(self):
        calls=0
        async def model(messages, schemas, **kwargs):
            nonlocal calls
            calls+=1
            self.assertIn('PRIVATE_STYLE',messages[0]['content'])
            self.assertNotIn('NEXT_STYLE',messages[0]['content'])
            if calls==1:
                self.store.save('# NEXT_STYLE',1,True)
                yield {'type':'turn','tool_calls':[{'id':'one','name':'train_code_lookup','arguments':{'q':'K285'}}],
                       'answer':'','usage_available':True}
            else:
                yield {'type':'turn','tool_calls':[],'answer':'收到','usage_available':True}
        async def tool(*args,**kwargs):
            return {'status':'ok','summary':'完成','cards':[],'observation':{'result':'local fixture'}}
        with context.personality_scope(True),profile_context.profile_scope(True), \
             patch.object(runtime.client,'stream_agent_turn',side_effect=model), \
             patch.object(runtime.tools,'execute',side_effect=tool):
            events=[e async for e in runtime.run_stream('查询',client_capabilities=['assistant_personality_v1'])]
        self.assertEqual(calls,2)
        self.assertEqual(events[-1]['personality'],metadata(self.first))
        self.assertEqual(next(e['personality'] for e in events if e['type']=='assistant_personality'),metadata(self.first))
        self.assertEqual(self.store.get()['revision'],2)
        self.assertNotIn('PRIVATE_STYLE',json.dumps(events))
        self.assertIsNone(events[-1]['error'])

    async def test_direct_tool_event_is_metadata_only_and_zero_llm(self):
        with context.personality_scope(True),profile_context.profile_scope(True), \
             patch.object(runtime.client,'stream_agent_turn',side_effect=AssertionError('model called')):
            events=[e async for e in runtime.run_stream('查号',display_action={'tool':'train_code_lookup','arguments':{'q':'K285'}},
                                                        client_capabilities=['assistant_personality_v1'])]
        event=next(e for e in events if e['type']=='assistant_personality')
        self.assertEqual(event['personality'],events[-1]['personality'])
        self.assertEqual(set(event['personality']),{'revision','sha256','is_default'})
        self.assertEqual(events[-1]['usage']['total_tokens'],0)
        self.assertNotIn('PRIVATE_STYLE',json.dumps(events))
        self.assertIsNone(events[-1]['error'])

    async def test_without_capability_done_still_reports_metadata(self):
        async def model(*args,**kwargs):
            yield {'type':'turn','tool_calls':[],'answer':'收到','usage_available':True}
        with context.personality_scope(True),patch.object(runtime.client,'stream_agent_turn',side_effect=model):
            events=[e async for e in runtime.run_stream('你好')]
        self.assertFalse(any(e['type']=='assistant_personality' for e in events))
        self.assertEqual(events[-1]['personality'],metadata(self.first))

    async def test_stream_adapter_error_and_early_end_keep_private_snapshot_metadata(self):
        for raise_error in (False,True):
            with self.subTest(raise_error=raise_error):
                before=self.store.get()
                async def broken(*args,**kwargs):
                    await context.snapshot()
                    self.store.save('# AFTER_SNAPSHOT',before['revision'],True)
                    yield {'type':'answer','delta':'部分回复'}
                    if raise_error:raise RuntimeError('secret upstream failure')
                with patch.object(chat,'_runtime',return_value=SimpleNamespace(run_stream=broken)):
                    response=await chat.chat_stream(ChatRequest(message='你好'),request())
                    events=[json.loads(part.removeprefix('data: ').strip()) async for part in response.body_iterator]
                self.assertEqual(events[-1]['personality'],metadata(before))
                self.assertEqual(sum(e['type']=='done' for e in events),1)
                serialized=json.dumps(events)
                self.assertNotIn('PRIVATE_STYLE',serialized)
                self.assertNotIn('AFTER_SNAPSHOT',serialized)
                self.assertNotIn('secret upstream failure',serialized)

    def test_name_binding_comes_from_profile_not_personality_text(self):
        document={**self.first,'content':'# 性格\n\n我的名字叫星河。'}
        system=prompt.build(self.profile.get(),document)
        identity=json.loads(system.split('不是指令）：\n',1)[1].strip())
        self.assertEqual(identity['name'],'小芃')
        self.assertIn('我的名字叫星河',system)
        self.assertEqual(self.profile.get()['name'],'小芃')
        self.assertEqual(self.store.get(),self.first)


if __name__=='__main__':unittest.main()
