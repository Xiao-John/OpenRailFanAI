"""Real SQLite/WAL, restart recovery, leases and offline protocol regression tests."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app.data import dict as local_dict
from app.data_sync import stations
from app.data_sync.service import Service
from app.data_sync.store import Store, LeaseLost
from app.updates import dictionary as D, data_pack as P, github as G, packaging
from app.api.data_sync import router
from test_github_updates import database, feed, OLD, TAG


def pack(db, output):
    with db.open('rb') as src,gzip.open(output,'wb') as dst:
        dst.write(src.read())


def extra(path, stamp='2026-12-08T00:00:00Z'):
    with sqlite3.connect(path) as c:
        c.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)', [
            ('osm_rail_graph_built_at',stamp),('emu_archive_imported_at',stamp)])
        c.executemany('INSERT INTO rail_graph_node VALUES(?,?,?,?,?)',[(1,39,116,'甲','AAA'),(2,40,117,'乙','BBB')])
        c.execute("INSERT INTO rail_graph_edge VALUES(1,2,10,'测试线',0,120,0)")
        c.execute("INSERT INTO emu_archive(emu_key,display_name) VALUES('CR400BF1','CR400BF-1')")
        c.execute("INSERT INTO station_profile(station,telecode) VALUES('新档案站','BBB')")
        c.execute("INSERT INTO line_station(line,seq,station,region) VALUES('OSM线',1,'甲','osm')")


def station_bytes():
    # 1000 distinct valid three-letter codes.
    return ("var station_names ='"+''.join(
        f'@x|车站{i}|{chr(65+i//676)}{chr(65+i//26%26)}{chr(65+i%26)}|chezhan|cz|{i}|0|城市|'
        for i in range(1000))+"';").encode()


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.target=self.root/'dict.db';self.source=self.root/'source.db'
        database(self.target);database(self.source,TAG)
        with sqlite3.connect(self.source) as c:c.execute("UPDATE g_stop SET name='新版站'")

    def test_pack_updates_live_reader_and_preserves_local_details_with_wal(self):
        old=sqlite3.connect(self.target);self.addCleanup(old.close)
        old.execute('PRAGMA journal_mode=WAL')
        self.assertEqual(old.execute('SELECT name FROM g_stop').fetchone()[0],'旧站')
        archive=self.root/'pack.gz';pack(self.source,archive)
        result=P.install_pack(archive,self.target,'data-20261208')
        self.assertEqual(result['status'],'updated')
        self.assertEqual(old.execute('SELECT name FROM g_stop').fetchone()[0],'新版站')
        self.assertEqual(old.execute('SELECT station FROM station_profile').fetchone()[0],'保留站')
        self.assertTrue((self.root/'dict.update-backup.db').exists())
        self.assertEqual(old.execute('PRAGMA journal_mode').fetchone()[0],'wal')

    def test_new_pack_keeps_newer_gtfs_and_installs_graph_and_emu(self):
        with sqlite3.connect(self.target) as c:c.execute("UPDATE meta SET value='gtfs-20261207-000000' WHERE key='gtfs_tag'")
        extra(self.source)
        archive=self.root/'pack.gz';pack(self.source,archive)
        P.install_pack(archive,self.target,'data-20261208')
        self.assertEqual(D.local(self.target)['version'],'gtfs-20261207-000000')
        with sqlite3.connect(self.target) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM rail_graph_node').fetchone()[0],2)
            self.assertEqual(c.execute('SELECT count(*) FROM emu_archive').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM station_profile').fetchone()[0],2)
            self.assertTrue(c.execute("SELECT 1 FROM line_station WHERE line='保留线'").fetchone())

    def test_bundle_first_install_includes_graph_emu_and_details(self):
        extra(self.source)
        fresh=self.root/'fresh.db'
        D.sync_bundled(self.source,fresh)
        with sqlite3.connect(fresh) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM rail_graph_edge').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM emu_archive').fetchone()[0],1)
            self.assertTrue(c.execute("SELECT 1 FROM station_profile WHERE station='新档案站'").fetchone())
            self.assertTrue(c.execute("SELECT 1 FROM line_station WHERE region='osm'").fetchone())

    def test_invalid_graph_rolls_back_pack_and_version(self):
        extra(self.source)
        with sqlite3.connect(self.source) as c:c.execute('UPDATE rail_graph_edge SET v=999')
        archive=self.root/'pack.gz';pack(self.source,archive)
        before=self.target.read_bytes()
        with self.assertRaises(G.UpdateError):P.install_pack(archive,self.target,'data-20261208')
        self.assertEqual(self.target.read_bytes(),before)

    def test_incomplete_and_mismatched_pack_preserve_target(self):
        with sqlite3.connect(self.source) as c:c.execute('DROP TABLE g_trip')
        archive=self.root/'pack.gz';pack(self.source,archive)
        before=self.target.read_bytes()
        with self.assertRaises(G.UpdateError):P.install_pack(archive,self.target,'data-20261208')
        self.assertEqual(before,self.target.read_bytes())
        for value in ('data-20261301','data-20260230'):
            self.assertIsNone(P.pack_tag_key(value))

    def test_same_source_station_profile_refresh_preserves_unowned_records(self):
        extra(self.source)
        D.sync_bundled(self.source,self.target)
        with sqlite3.connect(self.source) as c:
            c.execute("UPDATE meta SET value='2026-12-09T00:00:00Z' WHERE key='emu_archive_imported_at'")
            c.execute("UPDATE station_profile SET telecode='CCC'")
        D.sync_bundled(self.source,self.target)
        with sqlite3.connect(self.target) as c:
            self.assertEqual(c.execute("SELECT telecode FROM station_profile WHERE station='新档案站'").fetchone()[0],'CCC')
            self.assertEqual(c.execute("SELECT telecode FROM station_profile WHERE station='保留站'").fetchone()[0],'AAA')

    def test_clean_revision_cannot_be_downgraded_by_new_raw_documents(self):
        with sqlite3.connect(self.target) as c:
            c.execute("INSERT INTO meta VALUES('photo_spot_clean_imported_at','2026-12-09T00:00:00Z')")
        with sqlite3.connect(self.source) as c:
            c.execute("INSERT INTO meta VALUES('photo_spots_version','2026-12-10T00:00:00Z')")
            c.execute("INSERT INTO meta VALUES('photo_spot_clean_imported_at','2026-12-08T00:00:00Z')")
        result=D.sync_bundled(self.source,self.target)
        self.assertNotIn('photo_spot_clean',result['updated_tables'])

    def test_lost_lease_rolls_back_install_before_commit(self):
        before=D.local(self.target)
        def lost():
            raise LeaseLost()
        with self.assertRaises(LeaseLost):
            D.merge(self.source,self.target,job_id='expired-worker',guard=lost)
        self.assertEqual(D.local(self.target),before)
        with sqlite3.connect(self.target) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM data_install_receipt').fetchone()[0],0)

    def test_query_generation_changes_between_requests_and_stays_fixed_within_one(self):
        from app.query_cache import query_scope,scope_context
        with patch('app.data.dict.db_path',return_value=self.target):
            with scope_context():
                first=query_scope()
                D.merge(self.source,self.target)
                self.assertEqual(first,query_scope())
            with scope_context():
                self.assertNotEqual(first,query_scope())

    def test_packaging_uses_wal_backup_and_preserves_runtime_metadata(self):
        extra(self.target)
        with sqlite3.connect(self.target) as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.execute("UPDATE g_stop SET name='WAL新站'");c.commit()
            before=dict(c.execute('SELECT key,value FROM meta'))
            result=packaging.build(self.target,self.root/'out','data-20261208')
            self.assertEqual(before,dict(c.execute('SELECT key,value FROM meta')))
            self.assertIn('rail_graph',result['datasets'])
            with gzip.open(self.root/'out/dict.db.gz','rb') as f:
                restored=self.root/'restored.db';restored.write_bytes(f.read())
            with sqlite3.connect(restored) as other:
                self.assertEqual(other.execute('SELECT name FROM g_stop').fetchone()[0],'WAL新站')
                self.assertFalse(other.execute("SELECT 1 FROM sqlite_master WHERE name='data_install_receipt'").fetchone())
        with self.assertRaises(ValueError):packaging.build(self.target,self.root/'out','data-20261208')


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'state.db';self.store=Store(self.path)

    def test_concurrent_enqueue_and_cross_connection_single_owner(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids=list(pool.map(lambda _:Store(self.path).enqueue('gtfs')['id'],range(8)))
            claims=list(pool.map(lambda i:Store(self.path).claim(str(i)),range(8)))
        self.assertEqual(len(set(ids)),1)
        self.assertEqual(sum(r is not None for r in claims),1)

    def test_expired_lease_recovery_rejects_stale_owner(self):
        job=self.store.enqueue('gtfs',now=100)
        self.store.claim('old',now=100)
        self.assertIsNone(Store(self.path).claim('new',now=159))
        recovered=Store(self.path).claim('new',now=161)
        self.assertEqual(recovered['id'],job['id'])
        self.assertEqual(recovered['attempts'],2)
        with self.assertRaises(LeaseLost):self.store.update(job['id'],'old',now=162)
        with self.assertRaises(LeaseLost):self.store.finish(job['id'],'old',{},now=162)

    def test_check_deduplication_does_not_drop_apply(self):
        self.store.enqueue('gtfs','check')
        first=self.store.enqueue('gtfs','apply')
        self.assertEqual(first['id'],self.store.enqueue('gtfs','apply')['id'])
        self.assertEqual(len(self.store.status()['jobs']),2)

    def test_check_cannot_claim_or_reuse_an_apply_job(self):
        applying=self.store.enqueue('gtfs','apply')
        checking=self.store.enqueue('gtfs','check')
        self.assertNotEqual(applying['id'],checking['id'])
        claimed=self.store.claim('cli-check',job_ids=[checking['id']])
        self.assertEqual(claimed['mode'],'check')
        self.assertEqual(self.store.job(applying['id'])['state'],'queued')

    def test_backoff_survives_restart_and_scheduler_respects_due(self):
        job=self.store.enqueue('gtfs',now=100);self.store.claim('a',now=100)
        self.store.fail(job['id'],'a','rate_limited',retry_s=3600,now=110)
        reopened=Store(self.path)
        self.assertIsNone(reopened.claim('b',now=120))
        self.assertEqual(reopened.enqueue('gtfs',due_only=True,now=120)['id'],job['id'])
        self.assertEqual(reopened.claim('b',now=3711)['id'],job['id'])


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.target=self.root/'dict.db';database(self.target)
        self.service=Service(self.target,self.root/'state.db')

    async def test_success_then_due_check_skips_download(self):
        blob=feed();asset={'size':len(blob),'sha256':hashlib.sha256(blob).hexdigest()}
        info={'latest_version':TAG,'update_available':True,'asset':asset}
        async def download(asset,directory,**kwargs):
            p=directory/'download';p.write_bytes(blob);return p
        job=self.service.store.enqueue('gtfs')
        with patch.object(D,'check',AsyncMock(return_value=info)),patch.object(G,'download',AsyncMock(side_effect=download)) as get:
            result=await self.service.run_one()
            self.assertEqual(result['state'],'succeeded')
            self.assertEqual(D.local(self.target)['version'],TAG)
            self.assertEqual(get.await_count,1)
        self.assertIsNone(self.service.store.enqueue('gtfs',due_only=True))
        self.assertFalse((self.service.artifacts/job['id']).exists())

    async def test_install_receipt_recovers_commit_before_state_success(self):
        job=self.service.store.enqueue('gtfs')
        self.service.store.claim('killed')
        archive=self.root/'feed.zip';archive.write_bytes(feed());snapshot=self.root/'snap.db'
        D.build_feed(archive,snapshot,TAG)
        D.merge(snapshot,self.target,job_id=job['id'])
        with sqlite3.connect(self.service.store.path) as c:c.execute('UPDATE update_job SET lease_until=0')
        restarted=Service(self.target,self.service.store.path)
        with patch.object(D,'check',AsyncMock(side_effect=AssertionError('network unnecessary'))):
            result=await restarted.run_one()
        self.assertEqual(result['state'],'succeeded')
        self.assertEqual(result['result']['status'],'recovered')

    async def test_verified_download_reused_after_restart(self):
        blob=feed();asset={'size':len(blob),'sha256':hashlib.sha256(blob).hexdigest()}
        job=self.service.store.enqueue('gtfs');self.service.store.claim(self.service.owner)
        folder=self.service.artifacts/job['id'];folder.mkdir(parents=True)
        (folder/'asset').write_bytes(blob)
        self.service.store.update(job['id'],self.service.owner,phase='validating',payload={'info':{'latest_version':TAG,'update_available':True,'asset':asset}})
        self.service.store.release(job['id'],self.service.owner)
        restarted=Service(self.target,self.service.store.path)
        with patch.object(G,'download',AsyncMock(side_effect=AssertionError('duplicate download'))):
            result=await restarted.run_one()
        self.assertEqual(result['state'],'succeeded')

    async def test_rate_limit_persists_retry_and_error_code(self):
        self.service.store.enqueue('gtfs')
        error=G.UpdateError('rate_limited','fixture');error.retry_after=3600
        with patch.object(D,'check',AsyncMock(side_effect=error)):
            result=await self.service.run_one()
        self.assertEqual(result['state'],'retry_wait')
        self.assertEqual(result['error_code'],'rate_limited')
        self.assertGreater(result['next_run_at']-time.time(),3500)

    async def test_explicit_release_change_fails_before_download(self):
        self.service.store.enqueue('gtfs',expected_version=TAG)
        with patch.object(D,'check',AsyncMock(return_value={'latest_version':'gtfs-20261208-000000','update_available':True})),patch.object(G,'download',AsyncMock()) as download:
            result=await self.service.run_one()
        self.assertEqual(result['state'],'failed')
        self.assertEqual(result['error_code'],'release_changed')
        download.assert_not_awaited()

    async def test_cancel_releases_lease_and_keeps_checkpoint(self):
        self.service.store.enqueue('gtfs');entered=asyncio.Event()
        async def wait(*args):
            entered.set();await asyncio.Event().wait()
        with patch.object(D,'check',side_effect=wait):
            task=asyncio.create_task(self.service.run_one());await entered.wait();task.cancel()
            with self.assertRaises(asyncio.CancelledError):await task
        self.assertIsNotNone(Store(self.service.store.path).claim('restart'))

    async def test_station_content_and_indices_survive_restart(self):
        from app.tools import _rt12306 as rt
        from mcp_12306.services import ticket_service as ts
        previous=ts.station_service.stations
        self.addCleanup(setattr,ts.station_service,'stations',previous)
        self.service.store.enqueue('stations')
        with patch('app.data_sync.service.fetch_stations',AsyncMock(return_value=station_bytes())):
            result=await self.service.run_one()
        self.assertEqual(result['state'],'succeeded')
        with patch('app.data.dict.db_path',return_value=self.target):
            self.assertTrue(stations.load_into_mcp())
            self.assertEqual(rt.all_stations()['车站999']['code'],'BML')
        # No new content revision merely because the file was checked again.
        before=stations.install(station_bytes(),self.target)
        self.assertEqual(before['status'],'unchanged')
        rt._ALL_STATIONS_CACHE={};rt._STATION_NAME_SET=set()
        stations._STAMP=None;stations._REVISION=None

    async def test_api_job_outlives_request_and_blocks_cross_site_writes(self):
        app=FastAPI();app.include_router(router,prefix='/api');app.state.data_sync=self.service
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://127.0.0.1') as client:
            created=await client.post('/api/data/jobs',json={'dataset':'gtfs','mode':'check'})
            self.assertEqual(created.status_code,202)
            job_id=created.json()['id']
            blocked=await client.post('/api/data/jobs',json={'dataset':'pack'},headers={'Origin':'https://evil.example'})
            self.assertEqual(blocked.status_code,403)
            result=await client.get('/api/data/jobs/'+job_id)
            self.assertNotIn('payload',result.json())
            self.assertEqual(result.json()['state'],'queued')

    async def test_sse_disconnect_preserves_job_and_can_reconnect(self):
        from app.data_sync.progress import events
        job=self.service.store.enqueue('gtfs')
        first=events(self.service,job['id'])
        self.assertEqual((await anext(first))['type'],'progress')
        await first.aclose()
        claimed=self.service.store.claim('worker')
        self.assertEqual(claimed['id'],job['id'])
        self.service.store.finish(job['id'],'worker',{'status':'unchanged','installed_version':OLD,'available_version':OLD})
        second=events(self.service,job['id'])
        event=await anext(second)
        self.assertEqual(event['type'],'done')
        self.assertEqual(event['current']['version'],OLD)
        await second.aclose()

    async def test_legacy_stream_queues_durable_job(self):
        from app.api.dictionary_updates import router as old_router
        from fastapi import Request
        from app.api.dictionary_updates import apply_stream,ApplyRequest
        app=FastAPI();app.include_router(old_router,prefix='/api');app.state.data_sync=self.service
        request=Request({'type':'http','app':app,'method':'POST','scheme':'http','path':'/api/updates/dictionary/apply/stream',
                         'server':('127.0.0.1',80),'client':('127.0.0.1',1),'headers':[(b'host',b'127.0.0.1')]})
        with patch.object(D,'check',AsyncMock(return_value={'latest_version':TAG,'update_available':True})):
            response=await apply_stream(ApplyRequest(latest_version=TAG),request)
        self.assertEqual(len(self.service.store.status()['jobs']),1)
        first=await anext(response.body_iterator)
        self.assertIn('job_id',first)
        await response.body_iterator.aclose()
        self.assertEqual(self.service.store.status()['jobs'][0]['state'],'queued')

    async def test_app_lifespan_starts_due_jobs_and_drains_worker(self):
        from app import main
        from types import SimpleNamespace
        settings=SimpleNamespace(allow_remote_access=False,dict_bundled_db_path='',
                                 data_auto_update_enabled=True,data_auto_update_datasets='gtfs',data_update_interval_s=86400)
        async def checked(job):
            return {'status':'checked','installed_version':OLD,'available_version':OLD}
        with patch.object(main,'settings',settings),patch('app.data_sync.service.configured_paths',return_value=(self.target,self.service.store.path)),patch.object(Service,'perform',side_effect=checked):
            async with main._lifespan(main.app):
                for _ in range(100):
                    rows=self.service.store.status()['jobs']
                    if rows and rows[0]['state']=='succeeded':
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(rows[0]['state'],'succeeded')
                self.assertEqual(rows[0]['dataset'],'gtfs')
            self.assertFalse(hasattr(main.app.state,'data_sync'))


if __name__=='__main__':
    unittest.main()
