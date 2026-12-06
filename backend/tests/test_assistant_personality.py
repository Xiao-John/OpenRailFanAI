"""Personal Markdown persistence, local editor boundaries and turn snapshots."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import httpx
from fastapi import FastAPI
from app.api import assistant_personality as api
from app.assistant_personality import context
from app.assistant_personality.store import Store, Conflict, MAX_BYTES, validate_content

DEFAULT = '# Personality\n\n温和、直接。'


class PersonalityStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/'nested'/'personality.db')
        p=patch('app.assistant_personality.store.load_text',return_value=DEFAULT)
        p.start();self.addCleanup(p.stop)

    def test_default_read_is_lazy_and_hash_matches_text(self):
        d=self.store.get()
        self.assertEqual(d['filename'],'personality.md')
        self.assertEqual(d['content'],DEFAULT)
        self.assertEqual(d['sha256'],sha256(DEFAULT.encode()).hexdigest())
        self.assertEqual(d['revision'],0)
        self.assertTrue(d['is_default'])
        self.assertFalse(self.store.path.exists())

    def test_save_restart_conflict_reset_and_default_update(self):
        saved=self.store.save('# 性格\r\n\r\n直接一点。\n',0,True)
        self.assertEqual(saved['content'],'# 性格\n\n直接一点。\n')
        self.assertEqual(saved['revision'],1)
        self.assertFalse(saved['is_default'])
        self.assertEqual(Store(self.store.path).get(),saved)
        with self.assertRaises(Conflict):self.store.save('过期',0,True)
        self.assertEqual(self.store.get(),saved)
        restored=self.store.reset(1,True)
        self.assertEqual(restored['revision'],2)
        self.assertEqual(restored['content'],DEFAULT)
        self.assertTrue(restored['is_default'])
        with patch('app.assistant_personality.store.load_text',return_value='# 新默认'):
            self.assertEqual(self.store.get()['content'],'# 新默认')
            self.assertEqual(self.store.get()['revision'],2)
        self.store.save(DEFAULT,2,True)
        self.assertFalse(self.store.get()['is_default'])

    def test_validation_counts_utf8_bytes_and_preserves_markdown(self):
        exact='叶'*(MAX_BYTES//3)+'x'*(MAX_BYTES%3)
        self.assertEqual(len(validate_content(exact).encode()),MAX_BYTES)
        for invalid in (None,7,'',' \n\t','\x00','\x1b[31m','\ud800',exact+'x'):
            with self.subTest(value=repr(invalid)[:40]),self.assertRaises(ValueError):
                self.store.save(invalid,0,True)
        self.assertFalse(self.store.path.exists())
        markdown='# 性格\n\n- **简短**\n- `literal ${name}`\n\t缩进\n'
        self.assertEqual(validate_content(markdown),markdown)
        for confirmed in (False,1,'true'):
            with self.assertRaises(ValueError):self.store.save(markdown,0,confirmed)
        for revision in (True,'0',-1,0.0):
            with self.assertRaises(ValueError):self.store.save(markdown,revision,True)
        self.assertFalse(self.store.path.exists())

    def test_concurrent_edits_one_wins(self):
        def edit(text):
            try:return self.store.save(text,0,True)['content']
            except Conflict:return None
        with ThreadPoolExecutor(max_workers=2) as executor:
            results=list(executor.map(edit,['第一份','第二份']))
        self.assertEqual(sum(r is not None for r in results),1)
        self.assertIn(self.store.get()['content'],results)
        self.assertEqual(self.store.get()['revision'],1)

    def test_post_write_error_rolls_back(self):
        original=self.store.save('原文',0,True)
        read=self.store._read;calls=0
        def fail(db):
            nonlocal calls
            calls+=1
            if calls==2:raise ValueError('synthetic failure')
            return read(db)
        with patch.object(self.store,'_read',fail),self.assertRaises(ValueError):
            self.store.save('不应提交',1,True)
        self.assertEqual(self.store.get(),original)


class PersonalityApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/'personality.db')
        for p in (patch.object(api,'get_store',return_value=self.store),
                  patch('app.assistant_personality.store.load_text',return_value=DEFAULT)):
            p.start();self.addCleanup(p.stop)
        self.app=FastAPI();self.app.include_router(api.router,prefix='/api')

    def client(self,host='127.0.0.1'):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app,client=(host,1234)),base_url='http://localhost')

    async def test_editor_end_to_end(self):
        async with self.client() as client:
            response=await client.get('/api/assistant/personality')
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers['cache-control'],'no-store')
            self.assertFalse(self.store.path.exists())
            response=await client.put('/api/assistant/personality',json={'content':'# 我的风格\n\n简洁一些。','expected_revision':0,'confirmed':True})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()['revision'],1)
            conflict=await client.put('/api/assistant/personality',json={'content':'过期','expected_revision':0,'confirmed':True})
            self.assertEqual(conflict.status_code,409)
            response=await client.post('/api/assistant/personality/reset',json={'expected_revision':1,'confirmed':True})
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.json()['is_default'])
            self.assertEqual(response.json()['revision'],2)

    async def test_strict_fields_and_utf8_limit(self):
        async with self.client() as client:
            base={'content':'# 正文','expected_revision':0,'confirmed':True}
            for changes in ({'filename':'../../other.md'},{'name':'新名字'},{'confirmed':1},
                            {'expected_revision':True},{'content':'叶'*6000},{'content':12},{'content':'  '}):
                response=await client.put('/api/assistant/personality',json={**base,**changes})
                self.assertEqual(response.status_code,422,changes)
            self.assertFalse(self.store.path.exists())

    async def test_remote_and_cross_origin_have_no_read_or_write_access(self):
        for host,headers in [('192.0.2.4',{}),('127.0.0.1',{'origin':'https://example.org'}),
                             ('127.0.0.1',{'sec-fetch-site':'cross-site'})]:
            async with self.client(host) as client:
                for method,path,body in [('GET','',None),('PUT','',{'content':'new','expected_revision':0,'confirmed':True}),
                                         ('POST','/reset',{'expected_revision':0,'confirmed':True})]:
                    response=await client.request(method,'/api/assistant/personality'+path,headers=headers,json=body)
                    self.assertEqual(response.status_code,403)
        self.assertFalse(self.store.path.exists())

    async def test_turn_snapshot_is_fixed_remote_default_and_isolated(self):
        self.store.save('本机人格',0,True)
        with patch.object(context,'get_store',return_value=self.store):
            state={}
            with context.personality_scope(True,state):
                first=await context.snapshot()
                self.store.save('下一轮人格',1,True)
                first['content']='caller mutation'
                self.assertEqual((await context.snapshot())['content'],'本机人格')
            with context.personality_scope(True,state):
                self.assertEqual((await context.snapshot())['content'],'本机人格')
            async def read(local):
                with context.personality_scope(local):return await context.snapshot()
            local,remote=await asyncio.gather(read(True),read(False))
            self.assertEqual(local['content'],'下一轮人格')
            self.assertEqual(remote['content'],DEFAULT)
            self.assertEqual(remote['revision'],0)
        with patch.object(context,'get_store',side_effect=AssertionError('remote must not read store')):
            self.assertEqual((await context.snapshot())['content'],DEFAULT)


if __name__=='__main__':unittest.main()
