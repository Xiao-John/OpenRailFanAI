"""Editing/truncation retracts evidence even if the replacement model request fails."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from app.api import memory_v2 as api
from app.memory_v2.store import Store, Conflict


class SourceEdits(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'memory.db')
        self.store.set_settings(enabled=True, advanced_enabled=True)

    def save(self, source='one', quote='我通常喜欢靠窗座位', text='用户通常喜欢靠窗座位', replace=False, *, session_id='chat'):
        job_id = self.store.enqueue_auto(session_id, source, quote)
        job = self.store.claim_auto()
        assert job and job['id'] == job_id
        self.store.apply_auto(job_id, job['lease'], [{'kind': 'preference', 'text': text, 'evidence': quote,
            'semantic_key': 'travel.seat.preference', 'replace': replace}])
        return self.store.list_records()['records'][0]

    def test_session_removal_clears_more_than_120_sources_and_pending_work(self):
        self.save()
        self.save('conflict', '我通常喜欢过道座位', '用户通常喜欢过道座位')
        draft = self.store.auto_status()['drafts'][0]
        self.store.enqueue_auto('chat', 'retry', '我通常喜欢安静机位')
        retry = self.store.claim_auto()
        self.store.fail_auto(retry['id'], retry['lease'])
        self.store.enqueue_auto('chat', 'running', '我通常喜欢早点出发')
        running = self.store.claim_auto()
        for index in range(121):
            self.store.enqueue_auto('chat', f'pending-{index}', '我通常喜欢靠窗座位')
        other = self.store.enqueue_auto('other', 'one', '我通常喜欢卧铺')
        self.assertTrue(self.store.retrieve('靠窗', session_id='other')['records'])
        result = self.store.retract_sources('chat', all_sources=True, operation_id='delete-session')
        self.assertEqual(result['sources'], 125)
        self.assertEqual(self.store.retrieve('靠窗', session_id='other')['records'], [])
        self.assertEqual(self.store.auto_status()['drafts'], [])
        with self.assertRaises(KeyError):
            self.store.confirm('chat', draft['draft_id'], True)
        with self.assertRaises(Conflict):
            self.store.apply_auto(running['id'], running['lease'], [])
        self.store.fail_auto(running['id'], running['lease'])
        self.assertEqual(self.store.claim_auto()['id'], other)
        with self.store.connection() as db:
            self.assertEqual(db.execute("""SELECT COUNT(*) FROM memory_jobs WHERE session_id='chat'
                AND (state!='cancelled' OR source_text!='' OR lease IS NOT NULL OR result IS NOT NULL)""").fetchone()[0], 0)
            for table in ('memory_changes', 'memory_evidence', 'records', 'terms'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)

    def test_session_receipts_are_scoped_and_independent_evidence_survives(self):
        row = self.save()
        self.save(session_id='other')
        self.store.retract_sources('chat', all_sources=True, operation_id='delete')
        kept = self.store.get(row['id'])
        self.assertEqual([item['session_id'] for item in kept['evidence']], ['other'])
        self.store.retract_sources('other', all_sources=True, operation_id='delete')
        self.assertEqual(self.store.list_records()['records'], [])

    def test_confirmed_automatic_draft_survives_without_retracted_quotes(self):
        row = self.save()
        self.save('conflict', '我通常喜欢过道座位', '用户通常喜欢过道座位')
        draft = self.store.auto_status()['drafts'][0]
        confirmed = self.store.confirm('chat', draft['draft_id'], True)
        self.assertEqual(confirmed['record']['source'], 'user')
        self.store.set_enabled(False)
        self.store.retract_sources('chat', all_sources=True)
        replay = self.store.confirm('chat', draft['draft_id'], True)
        self.assertEqual(replay['record']['text'], '用户通常喜欢过道座位')
        self.assertNotIn('evidence', replay['record'])
        self.assertEqual(self.store.get(row['id']), replay['record'])

    def test_deleted_session_does_not_resurface_through_undo(self):
        self.save()
        current = self.save('two', '我以后改成喜欢过道座位', '用户通常喜欢过道座位', True, session_id='other')
        self.store.retract_sources('chat', all_sources=True)
        self.assertEqual(self.store.get(current['id'])['text'], '用户通常喜欢过道座位')
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM memory_changes WHERE previous_payload IS NOT NULL').fetchone()[0], 0)
        self.assertEqual(self.store.undo_auto(current['id'], current['revision'])['status'], 'deleted')
        self.assertEqual(self.store.retrieve('靠窗', session_id='unrelated')['records'], [])

    def test_undo_and_session_retraction_restore_supported_then_manual_values(self):
        draft = self.store.propose('chat', fields={'kind': 'preference', 'text': '手动原始座位',
                                                   'semantic_key': 'travel.seat.preference'})
        self.store.confirm('chat', draft['draft_id'], True)
        first = self.save('one', '我以后改成喜欢靠窗座位', '用户通常喜欢靠窗座位', True)
        self.save('two', '我以后改成喜欢过道座位', '用户通常喜欢过道座位', True, session_id='other')
        last = self.save('three', '我以后改成喜欢安静座位', '用户通常喜欢安静座位', True, session_id='third')
        self.store.retract_sources('other', all_sources=True)
        restored = self.store.undo_auto(last['id'], last['revision'])['record']
        self.assertEqual(restored['text'], first['text'])
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT record_revision FROM memory_evidence').fetchone()[0], restored['revision'])
        self.store.retract_sources('chat', all_sources=True)
        self.assertEqual(self.store.get(last['id'])['text'], '手动原始座位')

    def test_receipt_failure_rolls_back_every_change_and_fence(self):
        original = self.save()
        guard = self.store.source_guard('chat', 'one')
        with self.store.connection() as db:
            db.execute("""CREATE TRIGGER abort_receipt BEFORE INSERT ON memory_retractions
                          BEGIN SELECT RAISE(ABORT,'receipt unavailable'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.retract_sources('chat', all_sources=True, operation_id='delete')
        self.assertEqual(self.store.get(original['id']), original)
        self.assertEqual(self.store.source_guard('chat', 'one'), guard)
        with self.store.connection() as db:
            db.execute('DROP TRIGGER abort_receipt')
        self.assertEqual(self.store.retract_sources('chat', all_sources=True, operation_id='delete')['sources'], 1)

    def test_replayed_older_operations_cannot_cancel_later_jobs(self):
        first = self.save()
        edited = self.store.retract_sources('chat', ['two', 'one'], operation_id='edit')
        self.save()
        removed = self.store.retract_sources('chat', all_sources=True, operation_id='delete')
        restarted = Store(self.store.path)
        guard = restarted.source_guard('chat', 'one')
        current = restarted.enqueue_auto('chat', 'one', '我通常喜欢靠窗座位', expected_source=guard)
        running = restarted.claim_auto()
        latest = restarted.source_guard('chat', 'one')
        self.assertEqual(restarted.retract_sources('chat', [], all_sources=True, operation_id='delete'), removed)
        self.assertEqual(restarted.retract_sources('chat', ['one', 'two', 'one'], operation_id='edit'), edited)
        with self.assertRaises(Conflict):
            restarted.retract_sources('chat', ['one'], operation_id='delete')
        self.assertEqual(restarted.source_guard('chat', 'one'), latest)
        restarted.apply_auto(current, running['lease'], [{'kind': 'preference', 'text': first['text'],
            'evidence': '我通常喜欢靠窗座位', 'semantic_key': 'travel.seat.preference'}])
        self.assertEqual(restarted.retrieve('靠窗')['records'][0]['text'], first['text'])

    def test_session_generation_fences_unseen_messages_and_late_claims(self):
        other = self.store.source_guard('other', 'not-yet-enqueued')
        guard = self.store.source_guard('chat', 'not-yet-enqueued')
        self.store.retract_sources('chat', all_sources=True, operation_id='empty')
        self.assertEqual(self.store.source_guard('other', 'not-yet-enqueued'), other)
        self.assertIsNone(self.store.enqueue_auto('chat', 'not-yet-enqueued', '我通常喜欢靠窗座位', expected_source=guard))
        for index in range(4):
            source = f'late-{index}'
            guard = self.store.source_guard('chat', source)
            barrier = threading.Barrier(2)

            def enqueue():
                barrier.wait(timeout=5)
                return self.store.enqueue_auto('chat', source, '我通常喜欢靠窗座位', expected_source=guard)

            def retract():
                barrier.wait(timeout=5)
                return self.store.retract_sources('chat', all_sources=True, operation_id=source)

            with ThreadPoolExecutor(max_workers=2) as pool:
                late, removal = pool.submit(enqueue), pool.submit(retract)
                late.result(timeout=10)
                removal.result(timeout=10)
            self.assertIsNone(self.store.claim_auto())
            self.assertNotEqual(self.store.source_guard('chat', source), guard)
            self.assertEqual(self.store.source_guard('other', 'not-yet-enqueued'), other)

    def test_retract_before_failed_replacement_and_reuse_id(self):
        self.save()
        self.store.retract_sources('chat', ['one'])
        self.assertEqual(self.store.list_records()['records'], [])
        # The next request may fail without enqueueing replacement evidence.
        row = self.save('one', '我通常喜欢靠过道座位', '用户通常喜欢靠过道座位')
        self.assertEqual(row['text'], '用户通常喜欢靠过道座位')
        self.assertEqual(self.store.auto_status()['drafts'], [])

    def test_independent_support_and_explicit_user_edits_survive(self):
        row = self.save(); self.save('two')
        self.store.retract_sources('chat', ['one'])
        row = self.store.get(row['id'])
        self.assertEqual(len(row['evidence']), 1)
        draft = self.store.propose('chat', 'update', row['id'], {'text': '用户手动修订'}, expected_revision=row['revision'])
        self.store.confirm('chat', draft['draft_id'], True)
        self.store.retract_sources('chat', ['two'])
        self.assertEqual(self.store.get(row['id'])['text'], '用户手动修订')

    def test_truncating_all_contributing_sources_removes_old_versions(self):
        self.save()
        self.save('two', '我以后改成喜欢靠过道座位', '用户通常喜欢靠过道座位', True)
        self.store.retract_sources('chat', ['one', 'two'])
        self.assertEqual(self.store.list_records()['records'], [])

    def test_explicit_resend_can_relearn_a_previously_retracted_source(self):
        self.save()
        self.store.retract_sources('chat', ['one'])
        row = self.save()
        self.assertEqual(row['text'], '用户通常喜欢靠窗座位')
        self.assertEqual(len(self.store.get(row['id'])['evidence']), 1)

    def test_truncation_restores_supported_previous_preference(self):
        self.save()
        self.save('two', '我以后改成喜欢靠过道座位', '用户通常喜欢靠过道座位', True)
        self.store.retract_sources('chat', ['two'])
        self.assertEqual(self.store.list_records()['records'][0]['text'], '用户通常喜欢靠窗座位')
        self.store.retract_sources('chat', ['one'])
        self.assertEqual(self.store.list_records()['records'], [])

    def test_source_edit_migrates_restored_evidence_and_later_retracts_it(self):
        self.save()
        self.save('two', '我以后改成喜欢靠过道座位', '用户通常喜欢靠过道座位', True)
        self.store.enqueue_auto('chat', 'two', '查询明天时刻')
        row = self.store.list_records()['records'][0]
        self.assertEqual(row['text'], '用户通常喜欢靠窗座位')
        with self.store.connection() as db:
            evidence = db.execute('SELECT record_revision FROM memory_evidence WHERE record_id=?', (row['id'],)).fetchall()
        self.assertEqual([item[0] for item in evidence], [row['revision']])
        self.store.enqueue_auto('chat', 'one', '查询后天时刻')
        self.assertEqual(self.store.list_records()['records'], [])

    def test_manual_predecessor_survives_sequential_and_batched_retractions(self):
        for path in ('sequential', 'batch', 'enqueue'):
            with self.subTest(path=path):
                self.store = Store(Path(self.tmp.name) / (path + '.db'))
                self.store.set_settings(enabled=True, advanced_enabled=True)
                draft = self.store.propose('chat', 'create', fields={'kind': 'preference', 'text': '手动原始座位',
                                          'semantic_key': 'travel.seat.preference'})
                self.store.confirm('chat', draft['draft_id'], True)
                self.save('one', '我以后改成喜欢靠窗座位', '用户通常喜欢靠窗座位', True)
                self.save('two', '我以后改成喜欢靠过道座位', '用户通常喜欢靠过道座位', True)
                if path == 'sequential':
                    self.store.retract_sources('chat', ['two'])
                    self.assertEqual(self.store.list_records()['records'][0]['text'], '用户通常喜欢靠窗座位')
                    self.store.retract_sources('chat', ['one'])
                elif path == 'batch':
                    self.store.retract_sources('chat', ['one', 'two'])
                else:
                    self.store.enqueue_auto('chat', 'two', '查询明天时刻')
                    self.store.enqueue_auto('chat', 'one', '查询后天时刻')
                row = self.store.list_records()['records'][0]
                self.assertEqual(row['text'], '手动原始座位')
                self.assertEqual(row['source'], 'user')

    def test_retraction_skips_unsupported_history_and_keeps_independent_support(self):
        self.save()
        self.save('independent')
        self.save('two', '我以后改成喜欢靠过道座位', '用户通常喜欢靠过道座位', True)
        self.save('three', '我以后改成喜欢安静座位', '用户通常喜欢安静座位', True)
        self.store.retract_sources('chat', ['two'])
        self.assertEqual(self.store.list_records()['records'][0]['text'], '用户通常喜欢安静座位')
        self.store.retract_sources('chat', ['three'])
        row = self.store.list_records()['records'][0]
        self.assertEqual(row['text'], '用户通常喜欢靠窗座位')
        self.assertEqual(len(row['evidence']), 2)
        self.store.retract_sources('chat', ['one'])
        self.assertEqual(len(self.store.list_records()['records'][0]['evidence']), 1)
        self.store.retract_sources('chat', ['independent'])
        self.assertEqual(self.store.list_records()['records'], [])

    def test_requeue_uses_new_lease_and_rejects_old_background_result(self):
        identifier = self.store.enqueue_auto('chat', 'pending', '我喜欢靠窗座位')
        old = self.store.claim_auto()
        self.store.retract_sources('chat', ['pending'])
        self.assertEqual(identifier, self.store.enqueue_auto('chat', 'pending', '我喜欢靠窗座位'))
        current = self.store.claim_auto()
        self.assertNotEqual(old['lease'], current['lease'])
        with self.assertRaises(Conflict):
            self.store.apply_auto(identifier, old['lease'], [])
        self.store.apply_auto(identifier, current['lease'], [])

    def test_current_guard_relearns_original_text_after_disable_and_source_edit(self):
        original = self.save()
        self.store.set_enabled(False); self.store.set_enabled(True)
        self.save('one', '我改成喜欢靠过道座位', '用户通常喜欢靠过道座位', True)
        guard = self.store.source_guard('chat', 'one')
        identifier = self.store.enqueue_auto('chat', 'one', '我通常喜欢靠窗座位', expected_source=guard)
        job = self.store.claim_auto()
        self.assertIsNotNone(job)
        self.assertEqual(job['id'], identifier)
        self.assertEqual(job['generation'], guard['generation'])
        self.assertNotEqual(self.store.source_guard('chat', 'one'), guard)
        self.store.apply_auto(identifier, job['lease'], [{'kind': 'preference', 'text': original['text'],
            'evidence': '我通常喜欢靠窗座位', 'semantic_key': 'travel.seat.preference'}])
        self.assertEqual(self.store.list_records()['records'][0]['text'], original['text'])

    def test_clear_blocks_old_guard_but_current_guard_allows_explicit_resend(self):
        original = self.save()
        old_guard = self.store.source_guard('chat', 'one')
        self.store.clear(True)
        self.assertIsNone(self.store.enqueue_auto('chat', 'one', '我通常喜欢靠窗座位', expected_source=old_guard))
        self.store.enqueue_auto('chat', 'one', '我通常喜欢靠窗座位')
        self.assertIsNone(self.store.claim_auto())
        self.assertEqual(self.store.list_records()['records'], [])
        current_guard = self.store.source_guard('chat', 'one')
        identifier = self.store.enqueue_auto('chat', 'one', '我通常喜欢靠窗座位', expected_source=current_guard)
        job = self.store.claim_auto()
        self.assertIsNotNone(job)
        self.assertEqual(job['generation'], current_guard['generation'])
        self.store.apply_auto(identifier, job['lease'], [{'kind': 'preference', 'text': original['text'],
            'evidence': '我通常喜欢靠窗座位', 'semantic_key': 'travel.seat.preference'}])
        self.assertEqual(self.store.list_records()['records'][0]['text'], original['text'])

    def test_same_hash_done_job_from_old_generation_is_requeued_with_current_guard(self):
        self.save()
        self.store.set_enabled(False); self.store.set_enabled(True)
        guard = self.store.source_guard('chat', 'one')
        identifier = self.store.enqueue_auto('chat', 'one', '我通常喜欢靠窗座位', expected_source=guard)
        job = self.store.claim_auto()
        self.assertIsNotNone(job)
        self.assertEqual(job['id'], identifier)
        self.assertEqual(job['generation'], guard['generation'])
        self.assertEqual(self.store.list_records()['records'], [])

    def test_source_guard_fences_retraction_before_any_job_and_allows_new_request(self):
        guard = self.store.source_guard('chat', 'not-yet-enqueued')
        self.store.retract_sources('other-chat', ['not-yet-enqueued'])
        self.assertEqual(self.store.source_guard('chat', 'not-yet-enqueued'), guard)
        self.store.retract_sources('chat', ['unrelated-source'])
        self.assertEqual(self.store.source_guard('chat', 'not-yet-enqueued'), guard)
        self.store.retract_sources('chat', ['not-yet-enqueued'])
        self.assertIsNone(self.store.enqueue_auto('chat', 'not-yet-enqueued', '我喜欢靠窗座位', expected_source=guard))
        self.assertIsNone(self.store.claim_auto())
        current = self.store.source_guard('chat', 'not-yet-enqueued')
        identifier = self.store.enqueue_auto('chat', 'not-yet-enqueued', '我喜欢靠窗座位', expected_source=current)
        self.assertEqual(self.store.claim_auto()['id'], identifier)

    def test_source_guard_fences_clear_and_off_on_without_pending_jobs(self):
        for operation in ('clear', 'off-on'):
            with self.subTest(operation=operation):
                guard = self.store.source_guard('chat', operation)
                if operation == 'clear':
                    self.store.clear(True)
                else:
                    self.store.set_enabled(False)
                    self.store.set_enabled(True)
                self.assertIsNone(self.store.enqueue_auto('chat', operation, '我喜欢靠窗座位', expected_source=guard))
                self.assertIsNone(self.store.claim_auto())

    def test_late_enqueue_and_retraction_serialize_with_source_guard(self):
        for index in range(10):
            source = 'enqueue-race-' + str(index)
            guard = self.store.source_guard('chat', source)
            barrier = threading.Barrier(2)
            def enqueue():
                barrier.wait(timeout=5)
                return self.store.enqueue_auto('chat', source, '我喜欢靠窗座位', expected_source=guard)
            def retract():
                barrier.wait(timeout=5)
                return self.store.retract_sources('chat', [source])
            with ThreadPoolExecutor(max_workers=2) as pool:
                queued = pool.submit(enqueue)
                retracted = pool.submit(retract)
                queued.result(timeout=10)
                retracted.result(timeout=10)
            self.assertIsNone(self.store.claim_auto())

    def test_apply_and_source_retraction_serialize_without_orphan_evidence(self):
        for index in range(10):
            source = 'race-' + str(index)
            identifier = self.store.enqueue_auto('chat', source, '我喜欢靠窗座位')
            job = self.store.claim_auto()
            barrier = threading.Barrier(2)
            def apply():
                barrier.wait(timeout=5)
                try:
                    return self.store.apply_auto(identifier, job['lease'], [{'kind': 'preference', 'text': '用户喜欢靠窗座位',
                        'evidence': '我喜欢靠窗座位', 'semantic_key': 'travel.seat.preference'}])
                except Conflict:
                    return 'cancelled'
            def retract():
                barrier.wait(timeout=5)
                return self.store.retract_sources('chat', [source])
            with ThreadPoolExecutor(max_workers=2) as pool:
                applied = pool.submit(apply)
                retracted = pool.submit(retract)
                applied.result(timeout=10)
                retracted.result(timeout=10)
            self.assertEqual(self.store.list_records()['records'], [])
            with self.store.connection() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM memory_evidence').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT state,lease FROM memory_jobs WHERE id=?', (identifier,)).fetchone()[:], ('cancelled', None))

    def test_retraction_cancels_inflight_lease_even_when_memory_disabled(self):
        identifier = self.store.enqueue_auto('chat', 'pending', '我喜欢靠窗座位')
        job = self.store.claim_auto()
        self.store.retract_sources('other-chat', ['pending'])
        self.assertEqual(self.store.auto_status()['counts']['running'], 1)
        self.store.set_enabled(False)
        self.store.retract_sources('chat', ['pending'])
        with self.assertRaises(Conflict):
            self.store.apply_auto(identifier, job['lease'], [])

    async def test_local_api_validates_sources_and_blocks_remote_callers(self):
        row = self.save()
        app = FastAPI(); app.include_router(api.router, prefix='/api')
        with patch.object(api, 'get_store', return_value=self.store):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('127.0.0.1', 1)), base_url='http://local') as client:
                result = await client.post('/api/memory/v2/sources/retract', json={'session_id': 'chat', 'source_ids': ['one']})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(self.store.list_records()['records'], [])
                invalid = await client.post('/api/memory/v2/sources/retract', json={'session_id': 'chat', 'source_ids': ['x'] * 121})
                self.assertEqual(invalid.status_code, 422)
                remote = await client.post('/api/memory/v2/sources/retract', json={'session_id': 'chat', 'source_ids': []}, headers={'Origin': 'https://elsewhere.invalid'})
                self.assertEqual(remote.status_code, 403)


if __name__ == '__main__': unittest.main()
