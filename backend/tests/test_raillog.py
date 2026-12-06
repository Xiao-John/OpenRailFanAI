"""RailLog local persistence, explicit consent and truthful statistics."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from app.raillog.store import Store, Conflict, validate_fields
from app.raillog.context import session_context
from app.raillog import capabilities
from app.api import raillog

ENTRY = {'date': '2026-12-06', 'train_code': 'G1', 'from_station': '北京南', 'to_station': '上海虹桥', 'mileage_km': '0.1'}


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'journal.db')

    def save(self, fields=None):
        draft = self.store.propose('one', fields=fields or ENTRY)
        return self.store.confirm('one', draft['draft_id'], True)['record']

    def test_confirm_edit_scope_idempotence_and_restart(self):
        draft = self.store.propose('one', fields=ENTRY)
        self.assertEqual(self.store.query()['total'], 0)
        with self.assertRaises(KeyError):
            self.store.confirm('two', draft['draft_id'], True)
        for invalid in (False, 1, 'true', None):
            with self.assertRaises(ValueError):
                self.store.confirm('one', draft['draft_id'], invalid)
        first = self.store.confirm('one', draft['draft_id'], True, {'mileage_km': '0.2'})
        self.assertEqual(first, self.store.confirm('one', draft['draft_id'], True, {'mileage_km': '999'}))
        self.assertEqual(Store(self.store.path).query()['total'], 1)
        self.assertEqual(self.store.query()['items'][0]['mileage_km'], '0.2')

    def test_update_conflict_delete(self):
        row = self.save()
        a = self.store.propose('one', 'update', row['id'], {'notes': 'a'})
        b = self.store.propose('one', 'delete', row['id'])
        self.store.confirm('one', a['draft_id'], True)
        with self.assertRaises(Conflict):
            self.store.confirm('one', b['draft_id'], True)
        self.assertEqual(self.store.query()['items'][0]['notes'], 'a')
        d = self.store.propose('one', 'delete', row['id'])
        self.assertEqual(self.store.query()['total'], 1)
        self.assertEqual(self.store.confirm('one', d['draft_id'], True)['status'], 'deleted')
        self.assertEqual(self.store.query()['total'], 0)

    def test_concurrent_confirmation_exactly_once(self):
        d = self.store.propose('one', fields=ENTRY)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.store.confirm('one', d['draft_id'], True), range(4)))
        self.assertTrue(all(r == results[0] for r in results))
        self.assertEqual(self.store.query()['total'], 1)

    def test_exact_stats_missing_models_and_filters(self):
        self.save()
        self.save({**ENTRY, 'mileage_km': '0.2', 'emu_no': 'CR400BF-5033'})
        self.save({k: v for k, v in ENTRY.items() if k != 'mileage_km'})
        stats = self.store.stats('emu_model')
        self.assertEqual(stats['mileage_km'], '0.3')
        self.assertEqual(stats['mileage_missing_count'], 1)
        self.assertIsNone(stats['unlocked_models'])
        self.assertEqual(stats['observed_emu_models'], [])
        self.assertEqual(self.store.query(filter_emu='CR400BF-5033')['total'], 1)
        self.assertEqual(self.store.query(filter_station='南京南')['total'], 0)
        self.assertTrue(self.store.stats('station')['station_group_overlap'])
        self.assertEqual(self.store.query(limit=1, offset=1)['total'], 3)

    def test_favorites_and_exports(self):
        self.save({**ENTRY, 'notes': '=formula'})
        d = self.store.propose('one', 'favorite_add', fields={'kind': 'station', 'target': '北京南', 'label': '家'})
        row = self.store.confirm('one', d['draft_id'], True)['record']
        d = self.store.propose('one', 'favorite_update', row['id'], {'notes': '换乘'})
        self.store.confirm('one', d['draft_id'], True)
        document = json.loads(self.store.export())
        self.assertEqual(document['favorites'][0]['notes'], '换乘')
        self.assertEqual(document['entries'][0]['notes'], '=formula')
        self.assertIn("'=formula", self.store.export('csv'))
        d = self.store.propose('one', 'favorite_delete', row['id'])
        self.store.confirm('one', d['draft_id'], True)
        self.assertEqual(self.store.query('favorites')['total'], 0)

    def test_validation(self):
        for changes in ({'date': '2026-02-30'}, {'date': '20261206'}, {'mileage_km': '-1'}, {'mileage_km': 'NaN'}, {'mileage_km': '0.0001'}, {'mileage_km': True}, {'train_code': '胡编'}, {'from_station': ''}, {'unexpected': 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_fields({**ENTRY, **changes})
        with self.assertRaises(ValueError):
            self.store.propose(None, fields=ENTRY)


class ApiAndToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'journal.db')
        self.enterContext(patch.object(raillog, 'get_store', return_value=self.store))
        self.enterContext(patch.object(capabilities, 'get_store', return_value=self.store))
        self.app = FastAPI()
        self.app.include_router(raillog.router, prefix='/api')

    async def test_agent_only_proposes(self):
        with session_context('chat-1'):
            receipt = await capabilities.execute('raillog_propose_entry', ENTRY)
        self.assertEqual(receipt['cards'][0]['kind'], 'raillog_draft')
        self.assertEqual(self.store.query()['total'], 0)
        with self.assertRaises(ValueError):
            await capabilities.execute('raillog_propose_entry', ENTRY)
        self.assertNotIn('raillog_confirm', capabilities.SPECS)

    async def test_api_confirm_and_errors(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, client=('127.0.0.1', 123)), base_url='http://local') as client:
            draft = (await client.post('/api/raillog/drafts', json={'session_id': 'chat', 'fields': ENTRY})).json()
            url = '/api/raillog/drafts/' + draft['draft_id'] + '/confirm'
            self.assertEqual((await client.post(url, json={'session_id': 'other', 'confirmed': True})).status_code, 404)
            self.assertEqual((await client.post(url, json={'session_id': 'chat', 'confirmed': 'true'})).status_code, 422)
            response = await client.post(url, json={'session_id': 'chat', 'confirmed': True})
            self.assertEqual(response.status_code, 200)
            self.assertEqual((await client.get('/api/raillog/entries')).json()['total'], 1)
            self.assertEqual((await client.get('/api/raillog/export?format=csv')).status_code, 200)
            self.assertEqual((await client.get('/api/raillog/export?format=html')).status_code, 422)
            self.assertEqual((await client.post('/api/raillog/drafts', json={'session_id': 'chat', 'fields': ENTRY}, headers={'Origin': 'https://elsewhere'})).status_code, 403)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, client=('192.0.2.1', 123)), base_url='http://local') as client:
            self.assertEqual((await client.get('/api/raillog/entries')).status_code, 403)


if __name__ == '__main__':
    unittest.main()
