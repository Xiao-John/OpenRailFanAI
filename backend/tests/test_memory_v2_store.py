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

    def test_experimental_setting_persists_independently_and_atomically(self):
        self.assertFalse(self.store.settings()['advanced_enabled'])
        changed = self.store.set_settings(advanced_enabled=True)
        self.assertFalse(changed['enabled'])
        self.assertEqual(Store(self.path).settings(), changed)
        self.assertEqual(self.store.set_settings(advanced_enabled=True), changed)
        self.store.set_enabled(True)
        self.store.set_enabled(False)
        self.assertTrue(self.store.settings()['advanced_enabled'])
        before = self.store.settings()
        with patch.object(self.store, '_bump', side_effect=sqlite3.OperationalError('failure')):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.set_settings(enabled=True, advanced_enabled=False)
        self.assertEqual(self.store.settings(), before)
        exported = self.store.export()
        self.assertEqual(exported['schema_version'], 3)
        self.assertTrue(exported['settings']['advanced_enabled'])
        for fields in ({}, {'advanced_enabled': 1}, {'advanced_enabled': None}, {'unknown': True}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.store.set_settings(**fields)

    def test_v1_upgrade_preserves_records_pending_drafts_and_revision(self):
        old_path = Path(self.tmp.name) / 'v1.db'
        # Frozen schema from the version shipped before the experimental option.
        with sqlite3.connect(old_path) as db:
            db.executescript('''
                CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL, revision INTEGER NOT NULL);
                INSERT INTO settings VALUES(1,1,7);
                CREATE TABLE records (id TEXT PRIMARY KEY, payload TEXT NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, semantic_identity TEXT UNIQUE);
                CREATE TABLE terms (term TEXT NOT NULL, record_id TEXT NOT NULL, PRIMARY KEY(term,record_id));
                CREATE INDEX term_record ON terms(record_id);
                CREATE TABLE drafts (id TEXT PRIMARY KEY, session TEXT NOT NULL, operation TEXT NOT NULL, target_id TEXT, fields TEXT NOT NULL, expected_revision INTEGER, result TEXT);
                CREATE INDEX draft_target ON drafts(target_id);
                PRAGMA user_version=1;
            ''')
            payload = {'kind': 'preference', 'text': '喜欢靠窗座位', 'tags': [], 'source': 'user',
                       'scope': 'global', 'session_id': None, 'valid_from': None, 'expires_at': None,
                       'semantic_key': None, 'archived': False}
            db.execute('INSERT INTO records VALUES(?,?,?,?,?,NULL)',
                       ('old-record', json.dumps(payload), 3, '2026-12-01', '2026-12-07'))
            db.execute('INSERT INTO terms VALUES(?,?)', ('靠窗', 'old-record'))
            db.execute('INSERT INTO drafts VALUES(?,?,?,?,?,?,NULL)',
                       ('old-draft', 'one', 'update', 'old-record', json.dumps({**payload, 'text': '喜欢安静的座位'}), 3))
        with ThreadPoolExecutor(max_workers=4) as pool:
            snapshots = list(pool.map(lambda _: Store(old_path).settings(), range(4)))
        self.assertTrue(all(s == {'enabled': True, 'advanced_enabled': False, 'cross_session_enabled': False, 'revision': 7, 'schema_version': 3} for s in snapshots))
        upgraded = Store(old_path)
        self.assertEqual(upgraded.retrieve('靠窗')['refs'], [{'id': 'old-record', 'revision': 3}])
        result = upgraded.confirm('one', 'old-draft', True)
        self.assertEqual(result['record']['text'], '喜欢安静的座位')
        self.assertEqual(result['record']['revision'], 4)
        self.assertEqual(result['store_revision'], 8)

    def test_v2_upgrade_retains_the_previously_saved_experimental_option(self):
        path = Path(self.tmp.name) / 'v2.db'
        with sqlite3.connect(path) as db:
            db.executescript('''
                CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL, revision INTEGER NOT NULL, advanced_enabled INTEGER NOT NULL DEFAULT 0);
                INSERT INTO settings VALUES(1,0,9,1);
                PRAGMA user_version=2;
            ''')
        settings = Store(path).settings()
        self.assertFalse(settings['enabled'])
        self.assertTrue(settings['advanced_enabled'])
        self.assertFalse(settings['cross_session_enabled'])
        self.assertEqual(settings['revision'], 9)
        self.assertEqual(settings['schema_version'], 3)

    def downgrade_to_v4(self, db):
        db.execute('DROP TABLE memory_session_epochs')
        db.execute('DROP TABLE memory_retractions')
        db.execute('DROP INDEX memory_evidence_source')
        db.execute('PRAGMA user_version=4')

    def test_concurrent_v3_upgrade_preserves_public_contract_and_source_guards(self):
        self.store.set_settings(enabled=True, advanced_enabled=True)
        saved = self.save('保留已有手动记忆')
        # Internal v3 has the same public export contract, without source epochs.
        with sqlite3.connect(self.path) as db:
            self.downgrade_to_v4(db)
            db.execute('DROP TABLE memory_source_epochs')
            db.execute('PRAGMA user_version=3')
        with ThreadPoolExecutor(max_workers=8) as pool:
            snapshots = list(pool.map(lambda _: Store(self.path).source_guard('chat', 'message'), range(8)))
        self.assertTrue(all(snapshot == {'generation': 0, 'epoch': 0} for snapshot in snapshots))
        upgraded = Store(self.path)
        self.assertEqual(upgraded.get(saved['id'])['text'], '保留已有手动记忆')
        self.assertEqual(upgraded.export()['schema_version'], 3)
        self.assertEqual(upgraded.settings()['schema_version'], 3)
        with upgraded.connection() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 5)
        upgraded.retract_sources('chat', ['message'])
        self.assertEqual(upgraded.source_guard('chat', 'message'), {'generation': 0, 'epoch': 1})

    def test_concurrent_v4_upgrade_and_replayed_session_retraction_commit_once(self):
        self.store.set_settings(enabled=True, advanced_enabled=True)
        saved = self.save('人工确认的乘车偏好')
        self.store.retract_sources('other', ['one'])
        before = self.store.source_guard('other', 'one')
        self.store.enqueue_auto('chat', 'one', '我通常喜欢靠窗座位')
        with self.store.connection() as db:
            self.downgrade_to_v4(db)

        def upgrade_and_retract(_):
            return Store(self.path).retract_sources('chat', all_sources=True, operation_id='delete-1')

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(upgrade_and_retract, range(8)))
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(results[0]['sources'], 1)
        upgraded = Store(self.path)
        self.assertIsNone(upgraded.claim_auto())
        self.assertEqual(upgraded.source_guard('other', 'one'), before)
        self.assertEqual(upgraded.source_guard('chat', 'unseen')['session_epoch'], 1)
        self.assertEqual(upgraded.get(saved['id']), saved)
        self.assertEqual(upgraded.export()['schema_version'], 3)
        self.assertEqual(upgraded.settings()['schema_version'], 3)
        with upgraded.connection() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 5)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM memory_retractions').fetchone()[0], 1)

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
