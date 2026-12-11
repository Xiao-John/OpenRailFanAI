"""Automatic memory uses real temporary SQLite transactions and model fixtures."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app.memory_v2.store import Store, Conflict
from app.memory_v2 import automatic


class AdvancedMemory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'memory.db'
        self.store = Store(self.path)
        self.store.set_settings(enabled=True, advanced_enabled=True)

    def value(self, quote='我通常喜欢靠窗座位', **extra):
        return {'kind': 'preference', 'text': '用户通常喜欢靠窗座位', 'evidence': quote,
                'semantic_key': 'travel.seat.preference', **extra}

    def job(self, text='我通常喜欢靠窗座位', source='message-1'):
        identifier = self.store.enqueue_auto('one', source, text)
        job = self.store.claim_auto()
        self.assertEqual(job['id'], identifier)
        return job

    def apply(self, job, values=None):
        return self.store.apply_auto(job['id'], job['lease'], values if values is not None else [self.value()])

    def test_evidence_deduplication_and_restart(self):
        job = self.job()
        self.apply(job)
        self.assertEqual(self.store.enqueue_auto('one', 'message-1', '我通常喜欢靠窗座位'), job['id'])
        self.assertIsNone(Store(self.path).claim_auto())
        second = self.job(source='message-2')
        self.apply(second)
        records = self.store.list_records()['records']
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['revision'], 1)
        self.assertEqual(len(records[0]['evidence']), 2)
        self.assertTrue(records[0]['undo_available'])
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory_jobs WHERE source_text<>''").fetchone()[0], 0)

    def test_grounding_and_temporary_or_hypothetical_claims(self):
        text = '我通常喜欢靠窗座位。如果我住在南京，我想试试这里。'
        job = self.job(text)
        invalid = [self.value(evidence='我没有说过这句话'), self.value('如果我住在南京', kind='profile', text='用户住在南京', semantic_key='profile.home_city'),
                   self.value('我想试试这里'), self.value(kind='plan', expires_at=None)]
        result = self.apply(job, invalid)
        self.assertEqual(result['skipped'], 4)
        self.assertEqual(self.store.list_records()['records'], [])
        self.assertIsNone(self.store.enqueue_auto('one', 'private', '我喜欢靠窗，这次不要记住'))

    def test_conflict_draft_and_explicit_correction_undo(self):
        first = self.job(); self.apply(first)
        quote = '我喜欢靠过道座位'
        second = self.job(quote, 'message-2')
        result = self.apply(second, [self.value(quote, text='用户喜欢靠过道座位')])
        self.assertEqual(len(result['drafts']), 1)
        self.assertEqual(self.store.list_records()['records'][0]['text'], '用户通常喜欢靠窗座位')
        self.assertEqual(len(self.store.auto_status()['drafts']), 1)
        quote = '我以后改成喜欢靠过道座位'
        third = self.job(quote, 'message-3')
        self.apply(third, [self.value(quote, text='用户喜欢靠过道座位', replace=True)])
        current = self.store.list_records()['records'][0]
        self.assertEqual(current['revision'], 2)
        undone = self.store.undo_auto(current['id'], 2)
        self.assertEqual(undone['record']['text'], '用户通常喜欢靠窗座位')
        self.assertEqual(undone['record']['revision'], 3)
        with self.assertRaises(Conflict):
            self.store.undo_auto(current['id'], 2)

    def test_delete_and_clear_block_old_replays_and_inflight_results(self):
        first = self.job(); self.apply(first)
        row = self.store.list_records()['records'][0]
        delete = self.store.propose('one', 'delete', row['id'], expected_revision=row['revision'])
        self.store.confirm('one', delete['draft_id'], True)
        second = self.job(source='message-2')
        self.assertEqual(self.apply(second)['saved'], [])
        pending = self.job('我通常喜欢安静机位', 'message-3')
        self.store.clear(True)
        with self.assertRaises(Conflict):
            self.apply(pending)
        self.store.enqueue_auto('one', 'message-3', '我通常喜欢安静机位')
        self.assertIsNone(self.store.claim_auto())
        self.assertNotIn('我通常喜欢安静机位'.encode(), self.path.read_bytes())

    def test_master_off_cancels_work_and_preserves_subswitches(self):
        self.store.set_settings(cross_session_enabled=True)
        job = self.job()
        state = self.store.set_enabled(False)
        self.assertTrue(state['advanced_enabled'])
        self.assertTrue(state['cross_session_enabled'])
        with self.assertRaises(Conflict):
            self.apply(job)
        self.assertIsNone(self.store.claim_auto())
        self.assertIsNone(self.store.enqueue_auto('one', 'new', '我喜欢安静机位'))

    def test_edited_source_retracts_untouched_automatic_record(self):
        original = self.job(); self.apply(original)
        edited = self.job('我通常喜欢靠过道座位')
        self.assertEqual(self.store.list_records()['records'], [])
        self.apply(edited, [self.value('我通常喜欢靠过道座位', text='用户喜欢靠过道座位')])
        self.assertEqual(len(self.store.list_records()['records']), 1)

    def test_edit_preserves_other_support_and_can_return_to_original_text(self):
        first = self.job(); self.apply(first)
        repeated = self.job(source='message-2'); self.apply(repeated)
        edited = self.job('我通常喜欢靠过道座位')
        remaining = self.store.list_records()['records']
        self.assertEqual(len(remaining), 1)
        self.assertEqual(len(remaining[0]['evidence']), 1)
        self.apply(edited, [self.value('我通常喜欢靠过道座位', text='用户通常喜欢靠过道座位')])
        back = self.job('我通常喜欢靠窗座位')
        self.apply(back)
        self.assertEqual(self.store.list_records()['records'][0]['text'], '用户通常喜欢靠窗座位')

    def test_edit_to_nonpersonal_text_retracts_the_old_automatic_claim(self):
        first = self.job(); self.apply(first)
        self.store.enqueue_auto('one', 'message-1', '这条消息改为查询明天时刻。')
        self.assertEqual(self.store.list_records()['records'], [])
        self.assertIsNone(self.store.claim_auto())

    def test_atomic_commit_and_expired_lease(self):
        job = self.job()
        with patch.object(self.store, '_write', side_effect=sqlite3.OperationalError('fixture')):
            with self.assertRaises(sqlite3.OperationalError):
                self.apply(job)
        self.assertEqual(self.store.list_records()['records'], [])
        with self.store.connection() as db:
            db.execute("UPDATE memory_jobs SET due_at='2000-01-01' WHERE id=?", (job['id'],))
        resumed = Store(self.path).claim_auto()
        self.assertNotEqual(resumed['lease'], job['lease'])
        with self.assertRaises(Conflict):
            self.apply(job)
        self.apply(resumed)

    def test_scoped_plan_requires_future_expiry(self):
        quote = '我明天打算去拍车'
        expiry = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        job = self.job(quote)
        self.apply(job, [{'kind': 'plan', 'text': '明天去拍车', 'evidence': quote,
                          'semantic_key': 'plan.photography', 'scope': 'session', 'expires_at': expiry}])
        self.assertEqual(self.store.list_records()['records'], [])
        row = self.store.list_records(session_id='one')['records'][0]
        self.assertEqual(row['session_id'], 'one')
        self.assertTrue(row['expires_at'])

    def test_same_text_plan_extension_updates_dates_and_supports_undo(self):
        initial = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        extended = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        first = self.job('我明天打算去北京南拍车')
        plan = {'kind': 'plan', 'text': '去北京南拍车', 'semantic_key': 'plan.photography',
                'evidence': '我明天打算去北京南拍车', 'scope': 'session', 'expires_at': initial}
        self.apply(first, [plan])
        quote = '我现在把去北京南拍车的计划延期一周'
        next_job = self.job(quote, 'message-2')
        result = self.apply(next_job, [{**plan, 'evidence': quote, 'expires_at': extended, 'replace': True}])
        updated = self.store.list_records(session_id='one')['records'][0]
        self.assertEqual(updated['expires_at'], extended)
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(result['saved'], [{'id': updated['id'], 'revision': 2}])
        undone = self.store.undo_auto(updated['id'], 2, session_id='one')['record']
        self.assertEqual(undone['expires_at'], initial)
        self.assertEqual(undone['revision'], 3)

    def test_same_text_metadata_change_without_correction_remains_a_draft(self):
        first = self.job()
        self.apply(first)
        next_job = self.job('我通常喜欢靠窗座位', 'message-2')
        result = self.apply(next_job, [self.value(tags=['长途'])])
        self.assertEqual(result['saved'], [])
        self.assertEqual(len(result['drafts']), 1)
        self.assertEqual(self.store.list_records()['records'][0]['tags'], [])

    def test_evidence_does_not_exhaust_the_retrieval_budget(self):
        quote = '我通常喜欢靠窗座位。' + '这是我的长期偏好。' * 100
        for index in range(4):
            job = self.job(quote, f'message-{index}')
            self.apply(job, [self.value(quote)])
        row = self.store.list_records()['records'][0]
        self.assertEqual(len(row['evidence']), 4)
        found = self.store.retrieve('靠窗')
        self.assertEqual(len(found['records']), 1)
        self.assertTrue(found['records'][0]['evidence'][0]['quote_truncated'])
        self.assertLessEqual(len(found['records'][0]['evidence'][0]['quote']), 240)

    def test_undo_new_memory_prevents_automatic_recreation(self):
        job = self.job(); self.apply(job)
        row = self.store.list_records()['records'][0]
        self.assertEqual(self.store.undo_auto(row['id'], row['revision'])['status'], 'deleted')
        self.assertEqual(self.store.list_records()['records'], [])
        other = self.job(source='different-message')
        self.assertEqual(self.apply(other)['saved'], [])

    async def test_model_worker_json_is_grounded_and_provider_not_persisted(self):
        self.store.enqueue_auto('one', 'message-1', '我通常喜欢靠窗座位')
        async def model(prompt, **kwargs):
            payload = json.loads(prompt)
            self.assertEqual(payload['user_message'], '我通常喜欢靠窗座位')
            return json.dumps({'memories': [self.value()]}, ensure_ascii=False)
        with patch.object(automatic.client, 'chat', side_effect=model), patch.object(automatic.client, 'was_truncated', return_value=False):
            self.assertTrue(await automatic.process_one(self.store, {'api_key': 'TEST_SECRET_NEVER_PERSIST', 'model': 'fixture'}))
        self.assertEqual(len(self.store.list_records()['records']), 1)
        self.assertNotIn(b'TEST_SECRET_NEVER_PERSIST', self.path.read_bytes())

    async def test_worker_closure_during_extraction_discards_result(self):
        self.store.enqueue_auto('one', 'message-1', '我通常喜欢靠窗座位')
        async def model(*args, **kwargs):
            self.store.set_enabled(False)
            return json.dumps({'memories': [self.value()]}, ensure_ascii=False)
        with patch.object(automatic.client, 'chat', side_effect=model), patch.object(automatic.client, 'was_truncated', return_value=False):
            await automatic.process_one(self.store)
        self.assertEqual(self.store.list_records()['records'], [])


if __name__ == '__main__':
    unittest.main()
