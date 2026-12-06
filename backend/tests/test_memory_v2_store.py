"""Memory persistence, confirmation and grounded local retrieval, temp files only."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from app.memory_v2.store import Store, Conflict


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'memory.db'
        self.store = Store(self.path)

    def save(self, text='喜欢北京南站拍车', **fields):
        draft = self.store.propose('one', fields={'text': text, **fields})
        return self.store.confirm('one', draft['draft_id'], True)['record']

    def test_agent_proposal_revision_guard_and_plan_expiry(self):
        self.store.set_enabled(True)
        revision = self.store.settings()['revision']
        self.store.clear(True)
        with self.assertRaises(Conflict):
            self.store.propose('one', fields={'text':'旧请求候选'}, require_enabled=True, store_revision=revision)
        self.store.set_enabled(False)
        with self.assertRaises(Conflict):
            self.store.propose('one', fields={'text':'停用后候选'}, require_enabled=True)
        with self.assertRaises(ValueError):
            self.store.propose('one', fields={'kind':'plan','text':'明天去拍车'})
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM drafts').fetchone()[0], 0)

    def test_default_disabled_explicit_enable_and_zero_match(self):
        row = self.save()
        self.assertFalse(self.store.settings()['enabled'])
        self.assertEqual(self.store.retrieve('北京南')['records'], [])
        self.store.set_enabled(True)
        result = self.store.retrieve('北京南')
        self.assertEqual(result['refs'], [{'id': row['id'], 'revision': 1}])
        self.assertIn('北京', result['matched_reasons'][0]['matched_terms'])
        self.assertEqual(self.store.retrieve('深圳机场')['records'], [])
        self.assertEqual(self.store.retrieve('北京南', exclude_ids=[row['id']])['records'], [])
        self.store.set_enabled(False)
        self.assertEqual(self.store.retrieve('北京南')['records'], [])
        self.assertEqual(Store(self.path).settings(), self.store.settings())

    def test_confirmation_edit_session_strict_bool_and_idempotence(self):
        draft = self.store.propose('one', fields={'text': '北京南'})
        self.assertEqual(self.store.list_records()['records'], [])
        with self.assertRaises(KeyError):
            self.store.confirm('two', draft['draft_id'], True)
        for value in ('true', 1, False):
            with self.assertRaises(ValueError):
                self.store.confirm('one', draft['draft_id'], value)
        result = self.store.confirm('one', draft['draft_id'], True, {'text': '上海虹桥'})
        self.assertEqual(result, self.store.confirm('one', draft['draft_id'], True, {'text': '不会覆盖'}))
        self.assertEqual(self.store.get(result['record']['id'])['text'], '上海虹桥')

    def test_concurrent_confirm_exactly_once(self):
        draft = self.store.propose('one', fields={'text': '北京南'})
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.store.confirm('one', draft['draft_id'], True), range(4)))
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(len(self.store.list_records()['records']), 1)
        self.assertEqual(self.store.settings()['revision'], 1)

    def test_scope_time_archive_and_local_tags(self):
        self.store.set_enabled(True)
        scoped = self.save(scope='session', session_id='one')
        self.save(expires_at='2000-01-01')
        self.save(valid_from='2099-01-01')
        self.save(archived=True)
        tagged = self.save('喜欢安静的座位', tags=['北京南'])
        self.assertEqual({r['id'] for r in self.store.retrieve('北京南', 'one')['records']}, {scoped['id'], tagged['id']})
        self.assertEqual([r['id'] for r in self.store.retrieve('北京南', 'two')['records']], [tagged['id']])
        with self.assertRaises(KeyError):
            self.store.get(scoped['id'], 'two')
        with self.assertRaises(ValueError):
            self.store.propose('one', fields={'text': '北京南', 'scope': 'session', 'session_id': 'two'})

    def test_version_conflict_and_semantic_key(self):
        row = self.save(semantic_key='photo.preference')
        with self.assertRaises(Conflict):
            self.store.propose('one', 'update', row['id'], {'text': '上海'}, expected_revision=99)
        draft = self.store.propose('one', 'update', row['id'], {'text': '上海'}, expected_revision=1)
        stale = self.store.propose('one', 'archive', row['id'], expected_revision=1)
        self.store.confirm('one', draft['draft_id'], True)
        with self.assertRaises(Conflict):
            self.store.confirm('one', stale['draft_id'], True)
        duplicate = self.store.propose('one', fields={'text': '另一偏好', 'semantic_key': 'photo.preference'})
        with self.assertRaises(Conflict):
            self.store.confirm('one', duplicate['draft_id'], True)
        self.assertEqual(self.store.get(row['id'])['text'], '上海')

    def test_delete_physically_removes_body_and_drafts(self):
        marker = 'UNIQUEPRIVATEBODYBEIJING'
        row = self.save(marker)
        update = self.store.propose('one', 'update', row['id'], {'text': marker+'2'}, expected_revision=1)
        draft = self.store.propose('one', 'delete', row['id'], expected_revision=1)
        result = self.store.confirm('one', draft['draft_id'], True)
        self.assertEqual(result, self.store.confirm('one', draft['draft_id'], True))
        with self.assertRaises(KeyError):
            self.store.confirm('one', update['draft_id'], True)
        self.assertNotIn(marker.encode(), self.path.read_bytes())
        self.assertEqual(self.store.export()['records'], [])

    def test_clear_removes_contents_and_drafts(self):
        self.save('PRIVATEBODYTOCLEAR')
        draft = self.store.propose('one', fields={'text': 'PRIVATEBODYTOCLEAR'})
        before = self.store.settings()['revision']
        self.store.clear(True)
        self.assertGreater(self.store.settings()['revision'], before)
        self.assertNotIn(b'PRIVATEBODYTOCLEAR', self.path.read_bytes())
        self.assertEqual(self.store.export()['records'], [])
        with self.assertRaises(KeyError):
            self.store.confirm('one', draft['draft_id'], True)

    def test_budget_and_transaction_rollback(self):
        self.store.set_enabled(True)
        for i in range(12):
            self.save('北京南'+str(i))
        result = self.store.retrieve('北京南', char_budget=4000)
        self.assertLessEqual(len(result['records']), 8)
        self.assertLessEqual(len(json.dumps(result['records'], ensure_ascii=False))+len(json.dumps(result['refs']))+len(json.dumps(result['matched_reasons'], ensure_ascii=False)), 4000)
        draft = self.store.propose('one', fields={'text': '深圳北'})
        revision = self.store.settings()['revision']
        with patch.object(self.store, '_bump', side_effect=sqlite3.OperationalError('failure')):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.confirm('one', draft['draft_id'], True)
        self.assertEqual(self.store.settings()['revision'], revision)
        self.assertEqual(self.store.retrieve('深圳北')['records'], [])

    def test_validation(self):
        for fields in ({'text': ''}, {'text': 'x', 'kind': 'inferred'}, {'text': 'x', 'valid_from': '2026-02-30'}, {'text': 'x', 'expires_at': '2026-01-01', 'valid_from': '2027-01-01'}, {'text': 'x', 'tags': ['']}, {'text': 'x', 'archived': 1}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.store.propose('one', fields=fields)
        with self.assertRaises(ValueError):
            self.store.clear(1)


if __name__ == '__main__':
    unittest.main()
