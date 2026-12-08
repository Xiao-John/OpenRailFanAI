"""Local memory HTTP consent and trusted Agent context contracts."""
import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from app.api import memory_v2 as api
from app.memory_v2 import capabilities
from app.memory_v2.store import Store
from app.raillog.context import session_context


class MemoryAPI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/'memory.db')
        for target in (api,capabilities):
            p=patch.object(target,'get_store',return_value=self.store);p.start();self.addCleanup(p.stop)
        app=FastAPI();app.include_router(api.router,prefix='/api')
        self.app=app
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=('127.0.0.1',123)),base_url='http://local')
        self.addAsyncCleanup(self.client.aclose)

    async def call(self,method,path,**kw):
        return await self.client.request(method,'/api/memory/v2'+path,**kw)

    async def draft(self,**kw):
        r=await self.call('POST','/drafts',json={'session_id':'one','fields':{'kind':'preference','text':'喜欢靠窗座位'},**kw})
        self.assertEqual(r.status_code,200,r.text)
        return r.json()

    async def confirm(self,draft,**kw):
        return await self.call('POST',f"/drafts/{draft['draft_id']}/confirm",json={'session_id':'one','confirmed':True,**kw})

    async def test_strict_consent_and_unknown_fields(self):
        for value in (False,1,'true'):
            r=await self.call('PATCH','/settings',json={'enabled':True,'confirmed':value})
            self.assertEqual(r.status_code,422)
        for body in ({'enabled':'true','confirmed':True},{'enabled':True,'confirmed':True,'owner':'x'}):
            self.assertEqual((await self.call('PATCH','/settings',json=body)).status_code,422)
        self.assertEqual((await self.call('POST','/drafts',json={'session_id':'one','fields':{'text':'x','archived':'false'}})).status_code,422)
        self.assertEqual((await self.call('POST','/drafts',json={'session_id':'one','fields':{'text':'x','unexpected':1}})).status_code,422)

    async def test_experimental_settings_partial_patch_and_restart(self):
        defaults = (await self.call('GET', '/settings')).json()
        self.assertFalse(defaults['advanced_enabled'])
        self.assertFalse(defaults['enabled'])
        response = await self.call('PATCH', '/settings', json={'advanced_enabled': True, 'confirmed': True})
        self.assertEqual(response.status_code, 200, response.text)
        experimental = response.json()
        self.assertTrue(experimental['advanced_enabled'])
        self.assertFalse(experimental['enabled'])
        self.assertEqual(Store(self.store.path).settings(), experimental)
        same = await self.call('PATCH', '/settings', json={'advanced_enabled': True, 'confirmed': True})
        self.assertEqual(same.json(), experimental)
        # Existing clients send only enabled; their requests preserve the new setting.
        enabled = await self.call('PATCH', '/settings', json={'enabled': True, 'confirmed': True})
        self.assertTrue(enabled.json()['advanced_enabled'])
        both = await self.call('PATCH', '/settings', json={'enabled': False, 'advanced_enabled': False, 'confirmed': True})
        self.assertFalse(both.json()['enabled'])
        self.assertFalse(both.json()['advanced_enabled'])
        self.assertEqual(both.json()['revision'], enabled.json()['revision'] + 1)
        for body in ({'confirmed': True}, {'advanced_enabled': None, 'confirmed': True},
                     {'advanced_enabled': 'true', 'confirmed': True}, {'advanced_enabled': 1, 'confirmed': True},
                     {'advanced_enabled': True, 'confirmed': False}, {'enabled': None, 'advanced_enabled': True, 'confirmed': True}):
            with self.subTest(body=body):
                self.assertEqual((await self.call('PATCH', '/settings', json=body)).status_code, 422)

    async def test_confirmation_owner_and_conflict(self):
        d=await self.draft()
        self.assertEqual((await self.call('GET','/records')).json()['records'],[])
        self.assertEqual((await self.confirm(d,session_id='other')).status_code,404)
        r=await self.confirm(d);self.assertEqual(r.status_code,200,r.text)
        row=r.json()['record']
        stale=await self.draft(operation='delete',record_id=row['id'],expected_revision=row['revision'],fields={})
        change=await self.draft(operation='update',record_id=row['id'],expected_revision=row['revision'],fields={'text':'更喜欢一等座'})
        self.assertEqual((await self.confirm(change)).status_code,200)
        self.assertEqual((await self.confirm(stale)).status_code,409)
        self.assertEqual((await self.call('GET','/records/missing')).status_code,404)

    async def test_disabled_model_and_enabled_trusted_session(self):
        for name,args in [('memory_search',{'query':'座位'}),('memory_propose',{'fields':{'text':'偏好靠窗'}})]:
            with session_context('one'),self.assertRaises(ValueError):await capabilities.execute(name,args)
        await self.call('PATCH','/settings',json={'enabled':True,'confirmed':True})
        with session_context('one'):
            result=await capabilities.execute('memory_propose',{'fields':{'text':'偏好靠窗座位','scope':'session'}})
        self.assertEqual(result['cards'][0]['kind'],'memory_candidates')
        d=result['observation'];self.assertEqual(d['fields']['session_id'],'one')
        self.assertEqual((await self.confirm(d)).status_code,200)
        with session_context('one'):
            found=await capabilities.execute('memory_search',{'query':'靠窗'})
        self.assertTrue(found['observation']['records'])
        with session_context('other'):
            found=await capabilities.execute('memory_search',{'query':'靠窗'})
        self.assertFalse(found['observation']['records'])

    async def test_export_clear_and_management_while_disabled(self):
        draft=await self.draft()
        self.assertEqual((await self.confirm(draft)).status_code,200)
        self.assertFalse((await self.call('GET','/settings')).json()['enabled'])
        self.assertEqual((await self.call('GET','/export')).status_code,200)
        self.assertEqual((await self.call('POST','/clear',json={'confirmed':False})).status_code,422)
        self.assertEqual((await self.call('POST','/clear',json={'confirmed':True})).status_code,200)
        self.assertEqual((await self.call('GET','/records')).json()['records'],[])
        self.assertEqual((await self.call('POST','/import',json={'confirmed':True,'records':[]})).status_code,404)

    async def test_all_routes_guard_local_same_origin_and_offload(self):
        self.assertEqual((await self.call('GET','/settings',headers={'Origin':'https://evil.example'})).status_code,403)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app,client=('10.0.0.2',1)),base_url='http://local') as remote:
            self.assertEqual((await remote.get('/api/memory/v2/export')).status_code,403)
        main_thread=threading.get_ident();threads=[]
        original=self.store.settings
        def observed():
            threads.append(threading.get_ident());return original()
        with patch.object(self.store,'settings',side_effect=observed):
            self.assertEqual((await self.call('GET','/settings')).status_code,200)
        self.assertTrue(threads);self.assertTrue(all(t!=main_thread for t in threads))


if __name__=='__main__':unittest.main()
