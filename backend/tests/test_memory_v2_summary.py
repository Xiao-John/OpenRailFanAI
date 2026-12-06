"""Fresh local summary snapshots, stale response suppression and cancellation."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from app.api import memory_summary as api
from app.memory_v2.store import Store


class SummaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/'memory.db');self.store.set_enabled(True)
        for p in (patch.object(api,'get_store',return_value=self.store),
                  patch.object(api.get_settings(),'llm_mock',False)):
            p.start();self.addCleanup(p.stop)
        app=FastAPI();app.include_router(api.router,prefix='/api')
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=('127.0.0.1',1)),base_url='http://local')
        self.addAsyncCleanup(self.client.aclose)

    def save(self,text,session='one',scope='global'):
        fields={'text':text,'scope':scope}
        if scope=='session':fields['session_id']=session
        d=self.store.propose(session,fields=fields)
        return self.store.confirm(session,d['draft_id'],True)

    async def post(self,**body):
        return await self.client.post('/api/memory/v2/summary',json=body)

    async def test_fresh_session_snapshot_and_empty_no_model(self):
        with patch.object(api.client,'chat',new_callable=AsyncMock,return_value='总结') as model:
            result=await self.post();self.assertEqual(result.status_code,200);model.assert_not_called()
            self.save('喜欢靠窗');self.save('私人计划',session='two',scope='session')
            revision=self.store.settings()['revision']
            result=await self.post(session_id='one',expected_revision=revision,model='user-model')
            self.assertEqual(result.json(),{'summary':'总结','revision':revision,'records_read':1})
            prompt=model.call_args.args[0]
            self.assertIn('喜欢靠窗',prompt);self.assertNotIn('私人计划',prompt)
        self.assertIsNone(api.client._ACTIVE_PROVIDER.get())

    async def test_disabled_stale_and_untrusted_records(self):
        self.save('喜欢火车')
        with patch.object(api.client,'chat',new_callable=AsyncMock) as model:
            self.assertEqual((await self.post(expected_revision=0)).status_code,409)
            self.assertEqual((await self.post(records=['替换内容'])).status_code,422)
            self.assertEqual((await self.post(memory_mode='legacy')).status_code,422)
            self.store.set_enabled(False)
            self.assertEqual((await self.post()).status_code,409)
            model.assert_not_called()

    async def test_changes_during_generation_discard_summary(self):
        self.save('偏好靠窗')
        for mutate in (lambda:self.save('新内容'),lambda:self.store.set_enabled(False)):
            async def generate(*args,**kwargs):
                mutate();return '已过期摘要'
            with patch.object(api.client,'chat',side_effect=generate):
                result=await self.post();self.assertEqual(result.status_code,409,result.text)
                self.assertNotIn('已过期摘要',result.text)

    async def test_window_empty_truncated_and_unavailable(self):
        self.save('记忆内容'*300)
        with patch.object(api.client,'chat',new_callable=AsyncMock) as model:
            self.assertEqual((await self.post(context_tokens=1024)).status_code,413)
            model.assert_not_called()
        for answer in ('','有效内容'):
            with patch.object(api.client,'chat',new_callable=AsyncMock,return_value=answer),patch.object(api.client,'was_truncated',return_value=bool(answer)):
                self.assertEqual((await self.post(context_tokens=32000)).status_code,502)
        with patch.object(api.client,'chat',side_effect=api.client.LLMUnavailable('failed')):
            self.assertEqual((await self.post(context_tokens=32000)).status_code,503)

    async def test_cancel_propagates_and_restores_provider(self):
        self.save('喜欢动车');started=asyncio.Event();cleaned=asyncio.Event();restored=[]
        async def blocked(*args,**kwargs):
            started.set()
            try:await asyncio.Event().wait()
            finally:cleaned.set()
        async def run():
            before=api.client._ACTIVE_PROVIDER.get()
            try:await api.summary(api.SummaryRequest(provider='test',context_tokens=32000))
            finally:restored.append(api.client._ACTIVE_PROVIDER.get()==before)
        with patch.object(api.client,'chat',side_effect=blocked):
            task=asyncio.create_task(run());await asyncio.wait_for(started.wait(),1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):await task
        self.assertTrue(cleaned.is_set());self.assertEqual(restored,[True])

    async def test_same_origin_guard(self):
        response=await self.client.post('/api/memory/v2/summary',json={},headers={'Origin':'https://other.example'})
        self.assertEqual(response.status_code,403)


if __name__=='__main__':unittest.main()
