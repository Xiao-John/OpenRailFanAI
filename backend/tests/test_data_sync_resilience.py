"""Offline update fault injection with real, isolated SQLite databases."""
import asyncio
from contextlib import closing
from contextvars import ContextVar
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, Request

from app.api.dictionary_updates import DataPackApplyRequest, data_pack_apply_stream, router as dictionary_router
from app.data_sync import stations
from app.data_sync.progress import events
from app.data_sync.service import Service
from app.data_sync.store import LeaseLost, Store
from app.rail_code import dictionary as aliases
from app.updates import data_pack, dictionary, github, packaging
from test_data_sync import extra, pack, station_bytes
from test_github_updates import database, feed, release, OLD, TAG

ALIAS = {'effective_origin_date': '2026-11-25', 'rows': [['K285', '北京', '烟台', 'V25']]}
STAMP = '2026-12-10T00:00:00Z'


class TemporaryFiles:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root / 'dict.db'
        self.state = self.root / 'state.db'
        self.source = self.root / 'bundle.db'
        database(self.target)
        database(self.source, TAG)


class StationSnapshotTests(TemporaryFiles, unittest.TestCase):
    EARLY = '2026-12-08T00:00:00Z'
    LATE = '2026-12-09T18:30:00-08:00'  # 02:30 UTC on Dec 10, after STAMP.

    def metadata(self):
        with closing(sqlite3.connect(self.target)) as conn:
            return dict(conn.execute('SELECT key, value FROM meta'))

    def test_station_pack_validates_the_same_rows_as_direct_install(self):
        raw = station_bytes()
        stations.install(raw, self.target, fetched_at=self.EARLY)
        stations.install(raw, self.source, fetched_at=STAMP)
        before = self.target.read_bytes()
        for sql, expected in (
            ("DELETE FROM station_lookup WHERE code!='AAA'", 'empty_feed'),
            ("UPDATE station_lookup SET code='bad' WHERE code='AAA'", 'feed'),
            ("UPDATE station_lookup SET pinyin='bad1' WHERE code='AAA'", 'feed'),
            ("UPDATE station_lookup SET py_short='' WHERE code='AAA'", 'feed'),
            ("UPDATE station_lookup SET num=-1 WHERE code='AAA'", 'feed'),
            ("UPDATE station_lookup SET city=x'00' WHERE code='AAA'", 'feed'),
        ):
            with self.subTest(sql=sql):
                broken = self.root / 'broken.db'
                broken.write_bytes(self.source.read_bytes())
                with closing(sqlite3.connect(broken)) as conn, conn:
                    conn.execute(sql)
                with self.assertRaises(github.UpdateError) as build:
                    packaging.build(broken, self.root / 'out', 'data-20261211')
                self.assertEqual(build.exception.code, expected)
                archive = self.root / 'pack.gz'
                pack(broken, archive)
                with self.assertRaises(github.UpdateError) as install:
                    data_pack.install_pack(archive, self.target, 'data-20261211')
                self.assertEqual(install.exception.code, expected)
                self.assertEqual(self.target.read_bytes(), before)
        for invalid in (raw.replace(b'|AAA|', b'|bad|'), raw.replace(b'|chezhan|', b'|bad1|'),
                        raw.replace(b'|cz|0|', b'|cz|9223372036854775808|')):
            with self.assertRaises(github.UpdateError) as parse:
                stations.parse(invalid)
            self.assertEqual(parse.exception.code, 'feed')

    def test_same_digest_cannot_mask_changed_pack_rows(self):
        raw = station_bytes()
        stations.install(raw, self.target, fetched_at=self.EARLY)
        stations.install(raw, self.source, fetched_at=STAMP)
        with closing(sqlite3.connect(self.source)) as conn, conn:
            conn.execute("UPDATE station_lookup SET name='冒名车站' WHERE code='AAA'")
        before = self.target.read_bytes()
        with self.assertRaises(github.UpdateError) as install:
            dictionary.sync_bundled(self.source, self.target)
        self.assertEqual(install.exception.code, 'version')
        self.assertEqual(self.target.read_bytes(), before)

    def test_direct_recheck_blocks_older_bundle_and_retry_without_content_rotation(self):
        raw = station_bytes()
        old = raw.replace('车站0'.encode(), '过期车站'.encode())
        dictionary.merge(self.source, self.target)
        stations.install(raw, self.target, fetched_at=self.EARLY)
        stations.install(old, self.source, fetched_at=STAMP)
        before = self.metadata()
        with patch.object(dictionary, 'backup') as backup:
            self.assertEqual(stations.install(raw, self.target, fetched_at=self.LATE)['status'], 'unchanged')
            self.assertEqual(dictionary.sync_bundled(self.source, self.target)['status'], 'unchanged')
            retry = stations.install(old, self.target, fetched_at=STAMP)
            self.assertEqual(retry['status'], 'unchanged')
            self.assertEqual(retry['installed_version'], before['station_lookup_sha256'])
            backup.assert_not_called()
        self.assertEqual(self.metadata(), {**before, 'station_lookup_pulled_at': self.LATE})

    def test_bundled_recheck_and_direct_recheck_are_fenced_by_lease(self):
        raw = station_bytes()
        dictionary.merge(self.source, self.target)
        stations.install(raw, self.target, fetched_at=self.EARLY)
        stations.install(raw, self.source, fetched_at=self.LATE)
        before = self.metadata()

        def lost():
            raise LeaseLost()

        with patch.object(dictionary, 'backup') as backup:
            with self.assertRaises(LeaseLost):
                stations.install(raw, self.target, guard=lost, fetched_at=self.LATE)
            self.assertEqual(self.metadata(), before)
            with self.assertRaises(LeaseLost):
                dictionary.merge(self.source, self.target, bundled=True, guard=lost)
            self.assertEqual(self.metadata(), before)
            self.assertEqual(dictionary.sync_bundled(self.source, self.target)['status'], 'unchanged')
            old = raw.replace('车站0'.encode(), '过期车站'.encode())
            self.assertEqual(stations.install(old, self.target, fetched_at=STAMP)['status'], 'unchanged')
            backup.assert_not_called()
        self.assertEqual(self.metadata(), {**before, 'station_lookup_pulled_at': self.LATE})

    def test_pack_updates_station_content_then_only_advances_observation(self):
        raw = station_bytes()
        stations.install(raw, self.source, fetched_at=STAMP)
        archive = self.root / 'pack.gz'
        pack(self.source, archive)
        first = data_pack.install_pack(archive, self.target, 'data-20261210')
        self.assertIn('station_lookup', first['updated_tables'])
        stations.install(raw, self.source, fetched_at=self.LATE)
        pack(self.source, archive)
        second = data_pack.install_pack(archive, self.target, 'data-20261211')
        self.assertNotIn('station_lookup', second['updated_tables'])
        self.assertEqual(second['current']['version'], 'data-20261211')
        self.assertEqual(self.metadata()['station_lookup_pulled_at'], self.LATE)
        with closing(sqlite3.connect(self.target)) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM station_lookup').fetchone()[0], 1000)

    def test_lookup_revision_and_rows_share_one_wal_snapshot(self):
        from app.tools import _rt12306 as rt, station_lookup
        from mcp_12306.services import ticket_service as ts

        raw = station_bytes()
        original = stations.install(raw, self.target, fetched_at=self.EARLY)
        changed = hashlib.sha256(raw.replace('车站0'.encode(), '新车站'.encode())).hexdigest()
        connect = sqlite3.connect
        with closing(connect(self.target)) as writer, patch('app.data.dict.db_path', return_value=self.target), \
                patch.object(stations, '_STAMP', None), patch.object(stations, '_REVISION', None), \
                patch.object(ts.station_service, 'stations', []), patch.object(rt, '_ALL_STATIONS_CACHE', {}), \
                patch.object(rt, '_STATION_NAME_SET', set()), patch.object(station_lookup, '_PY_INDEX', {}), \
                patch.object(station_lookup, '_PY_INDEX_READY', False):
            writer.execute('PRAGMA journal_mode=WAL')

            def publish_before_rows(sql):
                if 'FROM station_lookup' in sql:
                    with writer:
                        writer.execute("UPDATE station_lookup SET name='新车站' WHERE code='AAA'")
                        writer.execute("UPDATE meta SET value=? WHERE key='station_lookup_sha256'", (changed,))

            def interleaved(*args, **kwargs):
                reader = connect(*args, **kwargs)
                reader.set_trace_callback(publish_before_rows)
                return reader

            with patch.object(sqlite3, 'connect', interleaved):
                self.assertTrue(stations.load_into_mcp())
            self.assertEqual(stations._REVISION, original['installed_version'])
            self.assertEqual(rt.all_stations()['车站0']['code'], 'AAA')
            self.assertTrue(stations.load_into_mcp())
            self.assertEqual(stations._REVISION, changed)
            self.assertEqual(rt.all_stations()['新车站']['code'], 'AAA')


class IntegrityTests(TemporaryFiles, unittest.TestCase):
    def test_interrupted_first_install_can_be_checked_again(self):
        fresh = self.root / 'fresh #1.db'

        def lost():
            raise LeaseLost()

        with self.assertRaises(LeaseLost):
            dictionary.merge(self.source, fresh, job_id='attempt', guard=lost)
        self.assertFalse(dictionary.local(fresh)['available'])
        self.assertFalse(data_pack.local(fresh)['available'])
        self.assertFalse((self.root / 'fresh #1.update-backup.db').exists())
        self.assertEqual(dictionary.merge(self.source, fresh)['current']['version'], TAG)

    def test_source_revision_is_pinned_even_with_a_concurrent_wal_writer(self):
        with closing(sqlite3.connect(self.source)) as producer:
            producer.execute('PRAGMA journal_mode=WAL')
            validate = dictionary._validate

            def publish_during_validation(conn):
                validate(conn)
                if conn.execute('PRAGMA journal_mode').fetchone()[0] == 'wal':
                    producer.execute("UPDATE g_stop SET name='并发写入'")
                    producer.commit()

            with patch.object(dictionary, '_validate', publish_during_validation):
                dictionary.merge(self.source, self.target)
            self.assertEqual(producer.execute('SELECT name FROM g_stop').fetchone()[0], '并发写入')
            with closing(sqlite3.connect(self.target)) as conn:
                self.assertEqual(conn.execute('SELECT name FROM g_stop').fetchone()[0], '旧站')

    def test_snapshot_too_large_cleans_up_without_touching_target(self):
        archive = self.root / 'too-large.gz'
        pack(self.source, archive)
        with patch.object(data_pack, 'MAX_COMPRESSED_BYTES', archive.stat().st_size - 1):
            with self.assertRaises(github.UpdateError) as oversized:
                data_pack.install_pack(archive, self.target, 'data-20261211')
        self.assertEqual(oversized.exception.code, 'size')
        self.assertFalse(list(self.root.glob('.dict-pack-*')))
        self.assertEqual(dictionary.local(self.target)['version'], OLD)

    def test_wal_pack_install_removes_all_staging_sidecars(self):
        extra(self.source)
        out = self.root / 'out'
        with closing(sqlite3.connect(self.source)) as producer:
            producer.execute('PRAGMA journal_mode=WAL')
            producer.execute("UPDATE g_stop SET name='来自 WAL'")
            producer.commit()
            packaging.build(self.source, out, 'data-20261211')
        data_pack.install_pack(out / 'dict.db.gz', self.target, 'data-20261211')
        with closing(sqlite3.connect(self.target)) as conn:
            self.assertEqual(conn.execute('SELECT name FROM g_stop').fetchone()[0], '来自 WAL')
        self.assertFalse(list(self.root.glob('.dict-pack-*')))

    def test_packaging_rejects_a_broken_graph_before_publication(self):
        extra(self.source)
        with closing(sqlite3.connect(self.source)) as conn, conn:
            conn.execute('UPDATE rail_graph_edge SET u=12345')
        out = self.root / 'out'
        with self.assertRaises(github.UpdateError) as broken:
            packaging.build(self.source, out, 'data-20261211')
        self.assertEqual(broken.exception.code, 'references')
        self.assertFalse(out.exists())
        self.assertFalse(list(self.root.glob('.pack-*')))

    def test_partial_datasets_cannot_erase_a_working_dictionary(self):
        extra(self.target)
        extra(self.source, STAMP)
        archive = self.root / 'pack.gz'
        before = self.target.read_bytes()
        for sql in (
            'DELETE FROM rail_graph_edge',
            "UPDATE rail_graph_edge SET dist_km='invalid'",
            'UPDATE rail_graph_edge SET dist_km=1e999',
            'UPDATE rail_graph_node SET station=NULL',
            'DELETE FROM emu_archive',
            f"INSERT INTO meta VALUES('station_lookup_pulled_at','{STAMP}')",
        ):
            with self.subTest(sql=sql):
                self.target.write_bytes(before)
                copy = self.root / 'broken.db'
                copy.write_bytes(self.source.read_bytes())
                with closing(sqlite3.connect(copy)) as conn, conn:
                    conn.execute(sql)
                pack(copy, archive)
                with self.assertRaises(github.UpdateError):
                    data_pack.install_pack(archive, self.target, 'data-20261211')
                self.assertEqual(self.target.read_bytes(), before)
                self.assertFalse((self.root / 'dict.update-backup.db').exists())

    def test_mixed_timezone_line_and_fare_versions_compare_instants(self):
        # 00:00 UTC+8 is still the previous day in UTC.
        for path, stamp in [(self.target, '2026-12-10T18:00:00Z'),
                            (self.source, '2026-12-11T00:00:00+08:00')]:
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.executemany('INSERT INTO meta VALUES(?,?)', [
                    ('lines_pulled_at', stamp), ('published_fares_pulled_at', stamp)])
                conn.execute('UPDATE line_master SET line=?', (path.stem,))
                conn.execute('INSERT INTO published_fare VALUES(?,?,?,?,?,?,?,?,?,?)',
                             ('G1', '甲', '乙', '2026-01-01', '2026-12-31', '一等座', '20', 'CNY', path.stem, stamp))
        result = dictionary.sync_bundled(self.source, self.target)
        self.assertEqual(result['updated_tables'], list(dictionary.GTFS_TABLES))
        with closing(sqlite3.connect(self.target)) as conn:
            self.assertEqual(conn.execute('SELECT line FROM line_master').fetchone()[0], 'dict')
            self.assertEqual(conn.execute('SELECT source FROM published_fare').fetchone()[0], 'dict')

    def test_noop_checks_do_not_rotate_good_backups_or_bump_generation(self):
        dictionary.merge(self.source, self.target)
        raw = station_bytes()
        stations.install(raw, self.target)
        aliases.install(ALIAS, STAMP, self.target)
        before = sorted((p.name, p.read_bytes()) for p in self.root.glob('dict.update-backup*.db'))
        self.assertEqual(len(before), 2)
        with closing(sqlite3.connect(self.target)) as conn:
            generation = conn.execute("SELECT value FROM meta WHERE key='data_generation'").fetchone()
        with patch.object(dictionary, 'backup', wraps=dictionary.backup) as backup:
            self.assertEqual(stations.install(raw, self.target, 'station-job')['status'], 'unchanged')
            self.assertEqual(aliases.install(ALIAS, STAMP, self.target, 'alias-job')['status'], 'unchanged')
            self.assertEqual(dictionary.merge(self.source, self.target, job_id='gtfs-job')['status'], 'unchanged')
            backup.assert_not_called()
        self.assertEqual(before, sorted((p.name, p.read_bytes()) for p in self.root.glob('dict.update-backup*.db')))
        with closing(sqlite3.connect(self.target)) as conn:
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='data_generation'").fetchone(), generation)

    def test_version_pin_cannot_join_unidentified_running_job(self):
        store = Store(self.state)
        job = store.enqueue('gtfs')
        store.claim('worker')
        with self.assertRaises(github.UpdateError) as conflict:
            store.enqueue('gtfs', expected_version=TAG)
        self.assertEqual(conflict.exception.code, 'busy')
        store.update(job['id'], 'worker', payload={'info': {'latest_version': TAG}})
        self.assertEqual(store.enqueue('gtfs', expected_version=TAG)['id'], job['id'])
        with self.assertRaises(github.UpdateError) as mismatch:
            store.enqueue('gtfs', expected_version=OLD)
        self.assertEqual(mismatch.exception.code, 'release_changed')

    def test_failed_history_is_bounded_and_active_job_stays_visible(self):
        store = Store(self.state)
        waiting = store.enqueue('stations', now=1)
        for now in range(2, 106):
            job = store.enqueue('gtfs', now=now)
            store.claim('test', now=now, job_ids=[job['id']])
            store.fail(job['id'], 'test', 'invalid_db', now=now)
        with closing(sqlite3.connect(self.state)) as conn:
            count = conn.execute("SELECT count(*) FROM update_job WHERE state='failed'").fetchone()[0]
            self.assertEqual(count, 100)
        self.assertIn(waiting['id'], [j['id'] for j in store.status()['jobs']])

    def test_restart_cleanup_only_removes_known_terminal_jobs(self):
        service = Service(self.target, self.state)
        completed = service.store.enqueue('gtfs')
        self.assertTrue(service.store.ready())
        service.store.claim('test')
        self.assertFalse(service.store.ready())
        service.store.finish(completed['id'], 'test', {'status': 'unchanged'})
        self.assertFalse(service.store.ready())
        queued = service.store.enqueue('pack')
        keep = [queued['id'], 'a' * 32, 'other']
        for name in [completed['id'], *keep]:
            (service.artifacts / name).mkdir(parents=True)
            (service.artifacts / name / 'asset').write_bytes(b'data')
        Service(self.target, self.state)._clean_artifacts()
        self.assertEqual({p.name for p in service.artifacts.iterdir()}, set(keep))


class SchedulingTests(TemporaryFiles, unittest.IsolatedAsyncioTestCase):
    def claim(self, store, mode, now, dataset='gtfs'):
        queued = store.enqueue(dataset, mode, now=now)
        return store.claim('owner', now=now, job_ids=[queued['id']])['id']

    def test_positive_and_failed_checks_keep_the_original_apply_schedule(self):
        store = Store(self.state)
        applied = self.claim(store, 'apply', 100)
        store.finish(applied, 'owner', {'status': 'updated'}, interval_s=60, now=101)
        checked = self.claim(store, 'check', 120)
        store.finish(checked, 'owner', {'status': 'checked', 'update_available': True,
                                       'installed_version': OLD, 'available_version': TAG}, now=121)
        self.assertEqual(store.status()['datasets'][0]['next_check_at'], 161)
        failed = self.claim(store, 'check', 140)
        store.fail(failed, 'owner', 'metadata', now=141)
        self.assertEqual(store.status()['datasets'][0]['next_check_at'], 161)
        reopened = Store(self.state)
        self.assertIsNone(reopened.enqueue('gtfs', due_only=True, now=160))
        self.assertEqual(reopened.enqueue('gtfs', due_only=True, now=161)['mode'], 'apply')

    def test_check_confirming_current_data_refreshes_interval(self):
        store = Store(self.state)
        job = self.claim(store, 'check', 10)
        store.finish(job, 'owner', {'status': 'checked', 'update_available': False}, interval_s=60, now=11)
        self.assertIsNone(store.enqueue('gtfs', due_only=True, now=70))
        self.assertEqual(store.enqueue('gtfs', due_only=True, now=71)['mode'], 'apply')

    def test_check_backoff_and_apply_retry_are_preserved_across_restarts(self):
        store = Store(self.state)
        checking = self.claim(store, 'check', 10)
        store.fail(checking, 'owner', 'rate_limited', retry_s=60, now=11)
        store = Store(self.state)
        self.assertIsNone(store.enqueue('gtfs', due_only=True, now=70))
        self.assertEqual(store.claim('owner', now=71)['id'], checking)
        store.finish(checking, 'owner', {'status': 'checked', 'update_available': True}, now=72)
        applying = store.enqueue('gtfs', due_only=True, now=73)
        self.assertEqual(store.claim('owner', now=73)['id'], applying['id'])
        store.fail(applying['id'], 'owner', 'busy', retry_s=60, now=74)
        checking = self.claim(store, 'check', 80)
        store.finish(checking, 'owner', {'status': 'checked', 'update_available': True}, now=81)
        store = Store(self.state)
        self.assertIsNone(store.claim('owner', now=133))
        self.assertEqual(store.claim('owner', now=134)['id'], applying['id'])

    async def test_only_enabled_datasets_get_an_automatic_job_after_a_check(self):
        service = Service(self.target, self.state)
        store = service.store
        for name in ('gtfs', 'pack'):
            checked = self.claim(store, 'check', 10, name)
            store.finish(checked, 'owner', {'status': 'checked', 'update_available': True}, now=11)
        for enabled in ((), ('gtfs',)):
            # Observe a single scheduling pass, stopping before any network work.
            with patch.object(store, 'ready', return_value=True), \
                    patch.object(service, 'run_one', AsyncMock(side_effect=asyncio.CancelledError)):
                with self.assertRaises(asyncio.CancelledError):
                    await service.serve(enabled)
            applying = [job['dataset'] for job in store.status()['jobs'] if job['mode'] == 'apply']
            self.assertEqual(applying, list(enabled))


class CancellationTests(TemporaryFiles, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = Service(self.target, self.state)

    def worker_gate(self):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        resume = threading.Event()
        self.addCleanup(resume.set)

        def pause():
            loop.call_soon_threadsafe(started.set)
            if not resume.wait(5):
                raise AssertionError('worker did not receive the resume signal')

        return pause, started, resume

    async def cancel_twice(self, task):
        for _ in range(2):
            self.assertTrue(task.cancel())
            await asyncio.sleep(0)
            self.assertFalse(task.done())

    async def test_cancel_during_both_claim_and_owner_release(self):
        store = self.service.store
        job = store.enqueue('stations')
        claim, release = store.claim, store.release
        pause_claim, claimed, resume_claim = self.worker_gate()
        pause_release, releasing, resume_release = self.worker_gate()

        def blocked_claim(*args, **kwargs):
            result = claim(*args, **kwargs)
            pause_claim()
            return result

        def blocked_release(*args, **kwargs):
            pause_release()
            return release(*args, **kwargs)

        with patch.object(store, 'claim', blocked_claim), patch.object(store, 'release', blocked_release), \
                patch.object(self.service, 'perform', AsyncMock()) as perform:
            task = asyncio.create_task(self.service.run_one())
            await asyncio.wait_for(claimed.wait(), 2)
            await self.cancel_twice(task)
            resume_claim.set()
            await asyncio.wait_for(releasing.wait(), 2)
            await self.cancel_twice(task)
            self.assertFalse(store.ready())
            resume_release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            perform.assert_not_awaited()
        self.assertEqual(store.claim('next')['id'], job['id'])

    async def test_nested_cancellation_drains_installer_before_handover(self):
        store = self.service.store
        job = store.enqueue('gtfs')
        started, cleaning, resume, cleaned = (asyncio.Event() for _ in range(4))

        async def perform(_):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await asyncio.wait_for(resume.wait(), 5)
                cleaned.set()

        with patch.object(self.service, 'perform', perform):
            task = asyncio.create_task(self.service.run_one())
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            await asyncio.wait_for(cleaning.wait(), 2)
            await self.cancel_twice(task)
            self.assertFalse(store.ready())
            resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(cleaned.is_set())
        self.assertEqual(store.claim('next')['id'], job['id'])

    async def test_busy_owner_cleanup_preserves_shutdown_and_lease_expiry(self):
        store = self.service.store
        job = store.enqueue('gtfs')
        started = asyncio.Event()

        async def perform(_):
            started.set()
            await asyncio.Event().wait()

        with patch.object(self.service, 'perform', perform), \
                patch.object(store, 'release', side_effect=sqlite3.OperationalError('database is locked')), \
                self.assertLogs('railfan.data_sync', level='WARNING'):
            task = asyncio.create_task(self.service.run_one())
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        expired = store.job(job['id'])['lease_until'] + 1
        self.assertEqual(store.claim('next', now=expired)['id'], job['id'])

    async def test_thread_failure_during_cancellation_preserves_caller_cancellation(self):
        pause, started, resume = self.worker_gate()
        context = ContextVar('update_job', default=None)
        context.set('claim')
        seen = []

        def failing():
            pause()
            seen.append(context.get())
            raise sqlite3.OperationalError('busy')

        task = asyncio.create_task(dictionary.run_io(failing))
        await asyncio.wait_for(started.wait(), 2)
        await self.cancel_twice(task)
        resume.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(seen, ['claim'])
        with self.assertRaises(sqlite3.OperationalError):
            await dictionary.run_io(failing)

    async def test_already_finished_and_cancelled_workers_settle(self):
        loop = asyncio.get_running_loop()
        done = loop.create_future()
        done.set_result('ok')
        self.assertEqual(await dictionary.wait_for_completion(done), 'ok')
        cancelled = loop.create_future()
        cancelled.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await dictionary.wait_for_completion(cancelled)
        failed = loop.create_future()
        task = asyncio.create_task(dictionary.wait_for_completion(failed))
        await asyncio.sleep(0)
        failed.set_exception(ValueError('worker exited'))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_request_cancel_scope_waits_for_worker(self):
        from anyio import CancelScope

        pause, started, resume = self.worker_gate()
        exited = threading.Event()

        def worker():
            pause()
            exited.set()

        async def disconnect():
            await asyncio.wait_for(started.wait(), 2)
            scope.cancel()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            resume.set()

        driver = asyncio.create_task(disconnect())
        with CancelScope() as scope:
            await dictionary.run_io(worker)
            self.fail('cancelled request resumed')
        self.assertTrue(exited.is_set())
        await driver


class DurableWorkerTests(TemporaryFiles, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = Service(self.target, self.state)

    async def test_pack_apply_checks_paginated_releases_once_and_verifies_the_download(self):
        app = FastAPI()
        app.state.data_sync = self.service
        request = Request({'type': 'http', 'app': app, 'method': 'POST', 'scheme': 'http',
                           'path': '/api/updates/dictionary/pack/apply/stream',
                           'server': ('127.0.0.1', 80), 'client': ('127.0.0.1', 1),
                           'headers': [(b'host', b'127.0.0.1')]})
        archive = self.root / 'dict.db.gz'
        pack(self.source, archive)
        blob = archive.read_bytes()
        version = 'data-20261211'
        entry = release(github.APP_REPO, version, blob, 'dict.db.gz')
        pages = [[{'tag_name': 'v2.2.2'}] * 50, [entry]]
        requested = []

        def handler(req):
            requested.append(str(req.url))
            return httpx.Response(200, content=blob)

        client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        with patch('app.api.dictionary_updates.data.db_path', return_value=self.target), \
                patch.object(github, 'metadata', AsyncMock(side_effect=pages)) as fetch, \
                patch.object(httpx, 'AsyncClient', lambda **kw: client(transport=transport, **kw)):
            response = await data_pack_apply_stream(DataPackApplyRequest(latest_version=version), request)
            result = await self.service.run_one()
            event = json.loads((await anext(response.body_iterator)).removeprefix('data: '))
            await response.body_iterator.aclose()
        self.assertEqual(fetch.await_count, 2)
        expected = github.asset_info(entry['assets'][0], github.APP_REPO, version, len(blob))
        self.assertEqual(requested, [expected['urls'][0]])
        self.assertEqual(result['state'], 'succeeded')
        self.assertEqual(event['current']['version'], version)
        self.assertEqual(event['status'], 'updated')

    async def test_http_precheck_is_not_reused_on_restart_or_after_expiry(self):
        for restart in (True, False):
            with self.subTest(restart=restart):
                info = {'latest_version': TAG, 'update_available': True}
                job = await self.service.enqueue_checked('gtfs', info)
                self.assertEqual(job['payload'], {'expected_version': TAG})
                if restart:
                    worker = Service(self.target, self.state)
                else:
                    worker = self.service
                    worker._checked['gtfs'] = (job['id'], 0, info)
                with patch.object(dictionary, 'check', AsyncMock(return_value={'latest_version': OLD})) as check, \
                        patch.object(github, 'download', AsyncMock()) as download:
                    result = await worker.run_one()
                check.assert_awaited_once()
                download.assert_not_awaited()
                self.assertEqual(result['error_code'], 'release_changed')

    async def test_resumed_station_job_does_not_downgrade_a_newer_snapshot(self):
        job = self.service.store.enqueue('stations')
        self.service.store.claim('old')
        raw = station_bytes()
        folder = self.service.artifacts / job['id']
        folder.mkdir(parents=True)
        (folder / 'stations.js').write_bytes(raw)
        self.service.store.update(job['id'], 'old', payload={
            'sha256': hashlib.sha256(raw).hexdigest(), 'fetched_at': '2026-12-09T00:00:00Z'})
        self.service.store.release(job['id'], 'old')
        newer = raw.replace('车站0'.encode(), '站名更新'.encode())
        latest = stations.install(newer, self.target, fetched_at=STAMP)
        with patch('app.data_sync.service.fetch_stations', AsyncMock(side_effect=AssertionError('no download'))):
            result = await Service(self.target, self.state).run_one()
        self.assertEqual(result['result']['status'], 'unchanged')
        self.assertEqual(result['result']['installed_version'], latest['installed_version'])
        with closing(sqlite3.connect(self.target)) as conn:
            self.assertEqual(conn.execute("SELECT name FROM station_lookup WHERE code='AAA'").fetchone()[0], '站名更新')

    async def test_resumed_archive_skips_download_after_app_bundle_catches_up(self):
        job = self.service.store.enqueue('gtfs')
        self.service.store.claim('old')
        self.service.store.update(job['id'], 'old', payload={'info': {'latest_version': TAG, 'update_available': True}})
        self.service.store.release(job['id'], 'old')
        dictionary.sync_bundled(self.source, self.target)
        with patch.object(github, 'download', AsyncMock(side_effect=AssertionError('no download'))):
            result = await Service(self.target, self.state).run_one()
        self.assertEqual(result['result']['status'], 'unchanged')
        self.assertEqual(result['result']['installed_version'], TAG)

    async def test_real_download_progress_does_not_write_sqlite_on_the_event_loop(self):
        job = self.service.store.enqueue('gtfs')
        blob = feed()
        asset = {'size': len(blob), 'sha256': hashlib.sha256(blob).hexdigest(),
                 'url': 'https://github.com/example/fixture.zip'}
        info = {'latest_version': TAG, 'update_available': True, 'asset': asset}
        client = httpx.AsyncClient
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=blob))
        writes = []
        update = self.service.store.update

        def observe(*args, **kwargs):
            payload = kwargs.get('payload', {})
            writes.append((threading.get_ident(), payload.get('progress', {}).get('stage')))
            return update(*args, **kwargs)

        with patch.object(dictionary, 'check', AsyncMock(return_value=info)), \
                patch.object(self.service.store, 'update', side_effect=observe), \
                patch.object(httpx, 'AsyncClient', lambda **kw: client(transport=transport, **kw)):
            result = await self.service.run_one()
        self.assertEqual(result['state'], 'succeeded')
        self.assertIn('verify', [stage for _, stage in writes])
        self.assertNotIn(threading.get_ident(), [worker for worker, _ in writes])
        self.assertFalse((self.service.artifacts / job['id']).exists())

    async def test_legacy_pack_stream_noop_skips_download_without_worker(self):
        app = FastAPI()
        app.include_router(dictionary_router, prefix='/api')
        version = 'data-20261211'
        info = {'latest_version': version, 'update_available': False,
                'asset': {'name': 'dict.db.gz'}, 'current': {'version': version}}
        with patch.object(data_pack, 'check', AsyncMock(return_value=info)), \
                patch.object(github, 'download', AsyncMock(side_effect=AssertionError('no download'))):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://localhost') as client:
                response = await client.post('/api/updates/dictionary/pack/apply/stream', json={'latest_version': version})
        self.assertEqual(response.status_code, 200)
        event = json.loads(response.text.removeprefix('data: '))
        self.assertEqual((event['type'], event['status']), ('done', 'unchanged'))

    async def test_check_and_unchanged_apply_streams_never_claim_updated(self):
        for dataset, updater, version in [('gtfs', dictionary, OLD), ('pack', data_pack, 'data-20261211')]:
            for mode, available, expected in [('check', True, 'checked'), ('apply', False, 'unchanged')]:
                with self.subTest(dataset=dataset, mode=mode):
                    job = self.service.store.enqueue(dataset, mode)
                    info = {'latest_version': version, 'update_available': available}
                    with patch.object(updater, 'check', AsyncMock(return_value=info)):
                        result = await self.service.run_one()
                    self.assertEqual(result['state'], 'succeeded')
                    event = await anext(events(self.service, job['id']))
                    self.assertEqual(event['type'], 'done')
                    self.assertEqual(event['status'], expected)
                    self.assertEqual(event['update_available'], available)
                    self.assertEqual(event['available_version'], version)

    async def test_cancel_during_claim_releases_lease_immediately(self):
        job = self.service.store.enqueue('gtfs')
        entered = threading.Event()
        proceed = threading.Event()
        exited = threading.Event()
        claim = self.service.store.claim

        def blocked(*args, **kwargs):
            entered.set()
            try:
                if not proceed.wait(5):
                    raise AssertionError('test stalled')
                return claim(*args, **kwargs)
            finally:
                exited.set()

        with patch.object(self.service.store, 'claim', blocked), patch.object(self.service, 'perform', AsyncMock()) as perform:
            task = asyncio.create_task(self.service.run_one())
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            task.cancel()
            proceed.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(await asyncio.to_thread(exited.wait, 2))
            perform.assert_not_awaited()
        restarted = Store(self.state).claim('restart')
        self.assertIsNotNone(restarted)
        self.assertEqual(restarted['id'], job['id'])

    async def test_heartbeat_error_drains_inflight_work_and_retries(self):
        self.service.store.enqueue('gtfs')
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def heartbeat(_job):
            await started.wait()
            raise sqlite3.OperationalError('database is locked')

        async def perform(_job):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with patch.object(self.service, 'heartbeat', heartbeat), patch.object(self.service, 'perform', perform):
            result = await self.service.run_one()
        self.assertTrue(stopped.is_set())
        self.assertEqual((result['state'], result['error_code']), ('retry_wait', 'busy'))

    async def test_busy_install_resumes_verified_archive_after_restart(self):
        job = self.service.store.enqueue('gtfs')
        blob = feed()
        info = {'latest_version': TAG, 'update_available': True,
                'asset': {'size': len(blob), 'sha256': hashlib.sha256(blob).hexdigest()}}

        async def download(_asset, directory, **kwargs):
            path = directory / 'archive'
            path.write_bytes(blob)
            return path

        original = sqlite3.connect

        def fast_connection(path, *args, **kwargs):
            if path == self.target:
                kwargs['timeout'] = 0.05
            return original(path, *args, **kwargs)

        with patch.object(dictionary, 'check', AsyncMock(return_value=info)) as check, \
                patch.object(github, 'download', AsyncMock(side_effect=download)) as get:
            with closing(sqlite3.connect(self.target)) as holder:
                holder.execute('BEGIN IMMEDIATE')
                with patch.object(sqlite3, 'connect', fast_connection):
                    result = await self.service.run_one()
                self.assertEqual((result['state'], result['error_code']), ('retry_wait', 'busy'))
                self.assertEqual(dictionary.local(self.target)['version'], OLD)
                holder.rollback()
            with closing(sqlite3.connect(self.state)) as conn, conn:
                conn.execute('UPDATE update_job SET next_run_at=0 WHERE id=?', (job['id'],))
            restarted = Service(self.target, self.state)
            result = await restarted.run_one()
            self.assertEqual(result['state'], 'succeeded')
            self.assertEqual(dictionary.local(self.target)['version'], TAG)
            self.assertFalse((self.service.artifacts / job['id']).exists())
            check.assert_awaited_once()
            get.assert_awaited_once()

    async def test_finish_failure_recovers_already_committed_data(self):
        job = self.service.store.enqueue('gtfs')

        async def commit(claimed):
            return dictionary.merge(self.source, self.target, job_id=claimed['id'])

        with patch.object(self.service, 'perform', commit), \
                patch.object(self.service.store, 'finish', side_effect=sqlite3.OperationalError('database is locked')):
            with self.assertRaises(sqlite3.OperationalError):
                await self.service.run_one()
        self.assertIsNone(self.service.store.job(job['id'])['owner'])
        with patch.object(dictionary, 'check', AsyncMock(side_effect=AssertionError('no refetch'))):
            recovered = await Service(self.target, self.state).run_one()
        self.assertEqual(recovered['result']['status'], 'recovered')

    async def test_lease_from_prior_attempt_cannot_mutate_reclaimed_job(self):
        job = self.service.store.enqueue('gtfs')
        entered = asyncio.Event()
        resumed = asyncio.Event()
        stale = []

        async def perform(claimed):
            if claimed['attempts'] == 1:
                entered.set()
                await resumed.wait()
                try:
                    self.service.guard(claimed)
                except LeaseLost:
                    stale.append(True)
                    raise
                return {'status': 'updated'}
            resumed.set()
            await first
            return {'status': 'unchanged'}

        with patch.object(self.service, 'perform', perform):
            first = asyncio.create_task(self.service.run_one())
            await entered.wait()
            with closing(sqlite3.connect(self.state)) as conn, conn:
                conn.execute('UPDATE update_job SET lease_until=0 WHERE id=?', (job['id'],))
            result = await self.service.run_one()
        self.assertEqual(stale, [True])
        self.assertEqual(result['result']['status'], 'unchanged')


if __name__ == '__main__':
    unittest.main()
