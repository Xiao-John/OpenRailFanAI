"""Restartable update executor. Network work is outside dictionary transactions."""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import random
import sqlite3
import shutil
import tempfile
import time
import uuid

import httpx

from app.data_sync.store import Store, LeaseLost, DATASETS
from app.updates import datasets, dictionary, data_pack, github

log = logging.getLogger('railfan.data_sync')
RETRYABLE = {'network', 'download', 'rate_limited', 'busy', 'timeout'}


def configured_paths():
    from app.config import get_settings
    from app.data.dict import db_path
    target = db_path()
    raw = get_settings().data_state_db_path
    state = Path(raw) if raw else target.with_name('data_state.db')
    if not state.is_absolute():
        state = target.parent / state
    return target, state


def file_digest(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(256*1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _failure_code(error):
    if isinstance(error, github.UpdateError):
        return error.code
    if isinstance(error, sqlite3.Error):
        return 'busy' if dictionary.is_busy(error) else 'database'
    if isinstance(error, TimeoutError):
        return 'timeout'
    if isinstance(error, httpx.HTTPError):
        return 'network'
    if isinstance(error, (ValueError, KeyError, TypeError)):
        return 'feed'
    return 'internal'


def local_version(target, dataset):
    if not target.exists():
        return None
    if dataset == 'rail_code':
        from app.rail_code.dictionary import current
        info = current(target)
        return info[0] if info else None
    key = {'gtfs': 'gtfs_tag', 'pack': 'data_pack_version', 'stations': 'station_lookup_sha256'}[dataset]
    with closing(sqlite3.connect(target.resolve().as_uri()+'?mode=ro', uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
            return None
        row = conn.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return row[0] if row else None


async def fetch_stations():
    from app.data_sync import stations
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False, follow_redirects=False) as client:
            async with client.stream('GET', stations.URL, headers={'User-Agent': 'OpenRailFanAI-data-sync'}) as response:
                if response.status_code in (403, 429):
                    error = github.UpdateError('rate_limited', '12306 站名表访问受限')
                    raw = response.headers.get('Retry-After', '')
                    error.retry_after = min(86400, int(raw)) if raw.isdigit() else None
                    raise error
                response.raise_for_status()
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > stations.MAX_BYTES:
                        raise github.UpdateError('size', '站名表体积超过上限')
        return bytes(raw)
    except httpx.HTTPError:
        raise github.UpdateError('network', '无法读取12306站名表') from None


class Service:
    def __init__(self, target: Path, state: Path, *, interval_s=86400):
        self.target = Path(target)
        if self.target.resolve()==Path(state).resolve():
            raise ValueError('任务状态库与公共词典须使用不同路径')
        self.store = Store(state)
        self.artifacts = self.store.path.parent / (self.store.path.stem+'-artifacts')
        self.interval_s = max(3600, interval_s)
        self.owner = uuid.uuid4().hex
        self._checked = {}

    async def enqueue_checked(self, dataset, info):
        """Reuse this process's immediately preceding updater.check() response."""
        job = await dictionary.run_io(self.store.enqueue, dataset, 'apply',
                                      expected_version=info['latest_version'])
        if job['state'] == 'queued':
            # One candidate per dataset. Only the issuing job may consume it.
            # Another worker or a restart performs its own metadata check.
            self._checked[dataset] = (job['id'], time.monotonic() + 30, info)
        return job

    async def checkpoint(self, job, phase, **payload):
        job['payload'].pop('progress',None)
        job['payload'].update(payload)
        await dictionary.run_io(self.store.update, job['id'], job['owner'], phase=phase, payload=job['payload'])

    def guard(self,job):
        """Fence a stale worker immediately before the public database commits."""
        self.store.update(job['id'], job['owner'])

    def progress(self, job, event, *, download=False):
        if time.monotonic()-job.get('_last_progress',0)<1 and event.get('stage') not in ('verify','validate'):
            return
        job['_last_progress']=time.monotonic()
        job['payload']['progress']=event
        # GTFS imports already run in a thread. Network callbacks run on the
        # request loop and must not wait there for an SQLite write lock.
        if download:
            return dictionary.run_io(self.store.update, job['id'], job['owner'], payload=job['payload'])
        self.store.update(job['id'], job['owner'], payload=job['payload'])

    async def archive(self, job, info):
        folder = self.artifacts / job['id']
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / 'asset'
        asset = info['asset']
        valid = (path.is_file() and path.stat().st_size == asset['size']
                 and await dictionary.run_io(file_digest, path) == asset['sha256'])
        if not valid:
            await self.checkpoint(job, 'downloading')
            # Only verified assets are shared across attempts. An expired
            # worker must never unlink its successor's in-flight download.
            with tempfile.TemporaryDirectory(dir=folder) as attempt:
                downloaded = await github.download(
                    asset, Path(attempt), progress=lambda event: self.progress(job, event, download=True))
                await self.checkpoint(job, 'validating')
                downloaded.replace(path)
        else:
            await self.checkpoint(job, 'validating')
        return path

    async def perform(self, job):
        target, dataset, mode = self.target, job['dataset'], job['mode']
        receipt = await dictionary.run_io(datasets.installed_receipt, target, job['id'])
        if receipt:
            return {'status': 'recovered', 'installed_version': await dictionary.run_io(local_version, target, dataset),
                    'available_version': receipt['version']}
        await self.checkpoint(job, 'checking')
        if dataset in ('gtfs', 'pack'):
            updater = dictionary if dataset == 'gtfs' else data_pack
            info = job['payload'].get('info')
            candidate = self._checked.get(dataset)
            if candidate and candidate[0] == job['id']:
                self._checked.pop(dataset, None)
                if info is None and time.monotonic() < candidate[1]:
                    info = candidate[2]
            resuming = info is not None
            if info is None:
                info = await updater.check(target)
            available = info.get('latest_version')
            if job['payload'].get('expected_version') and available!=job['payload']['expected_version']:
                raise github.UpdateError('release_changed','数据版本已变化，请重新检查')
            if 'info' not in job['payload']:
                await self.checkpoint(job, 'checking', info={
                    key: info.get(key) for key in ('latest_version', 'update_available', 'asset')})
            needs_update = info.get('update_available', False)
            if resuming and needs_update:
                key = dictionary.tag_key if dataset == 'gtfs' else data_pack.pack_tag_key
                current = key(await dictionary.run_io(local_version, target, dataset))
                latest = key(available)
                if current and latest and current >= latest:
                    needs_update = False
            if mode == 'check' or not needs_update:
                return {'status': 'checked' if mode == 'check' else 'unchanged',
                        'installed_version': await dictionary.run_io(local_version, target, dataset),
                        'available_version': available, 'update_available': needs_update}
            archive = await self.archive(job, info)
            if dataset == 'gtfs':
                # The decompressed SQLite snapshot and its journal belong to
                # one attempt and can be discarded even on a retryable error.
                with tempfile.TemporaryDirectory(dir=archive.parent) as attempt:
                    snapshot = Path(attempt) / 'snapshot.db'
                    await dictionary.run_io(dictionary.build_feed, archive, snapshot, available, lambda event:self.progress(job,event))
                    await self.checkpoint(job, 'installing')
                    result = await dictionary.run_io(dictionary.merge, snapshot, target, job_id=job['id'], guard=lambda:self.guard(job))
            else:
                await self.checkpoint(job, 'installing')
                result = await dictionary.run_io(data_pack.install_pack, archive, target, available, job['id'], guard=lambda:self.guard(job))
            return {'status': result['status'], 'installed_version': result['current']['version'], 'available_version': available}
        if dataset == 'stations':
            from app.data_sync import stations
            folder = self.artifacts / job['id']
            folder.mkdir(parents=True, exist_ok=True)
            raw_path = folder / 'stations.js'
            digest = job['payload'].get('sha256')
            fetched_at = job['payload'].get('fetched_at')
            raw = None
            if digest and fetched_at and raw_path.is_file() and raw_path.stat().st_size <= stations.MAX_BYTES:
                raw = await dictionary.run_io(raw_path.read_bytes)
            if raw is None or hashlib.sha256(raw).hexdigest() != digest:
                await self.checkpoint(job, 'downloading')
                raw = await fetch_stations()
                fetched_at = datetime.now(timezone.utc).isoformat()
                await dictionary.run_io(stations.parse, raw)
                digest = hashlib.sha256(raw).hexdigest()
                with tempfile.TemporaryDirectory(dir=folder) as attempt:
                    temporary = Path(attempt) / 'stations.tmp'
                    await dictionary.run_io(temporary.write_bytes, raw)
                    await self.checkpoint(job, 'validating', sha256=digest, fetched_at=fetched_at)
                    temporary.replace(raw_path)
            if mode == 'check':
                installed = await dictionary.run_io(local_version, target, dataset)
                return {'status': 'checked', 'installed_version': installed,
                        'available_version': digest, 'update_available': digest != installed}
            await self.checkpoint(job, 'installing')
            return await dictionary.run_io(stations.install, raw, target, job['id'],
                                           guard=lambda:self.guard(job), fetched_at=fetched_at)
        from app.rail_code import dictionary as aliases
        from app.rail_code.live_12306 import fetch_live_train_prefix
        package = job['payload'].get('snapshot')
        if package is None:
            await self.checkpoint(job, 'downloading')
            fetched = await fetch_live_train_prefix()
            snapshot={k:v for k,v in fetched['snapshot'].items() if k!='fetched_at'}
            package = {'snapshot': snapshot, 'published_at': fetched['fetched_at']}
            await dictionary.run_io(aliases.validate, package['snapshot'], package['published_at'])
            await self.checkpoint(job, 'validating', snapshot=package)
        current = await dictionary.run_io(aliases.current, target)
        # The content revision must not change merely because it was checked again.
        if current:
            previous = json.loads(current[2])
            if previous.get('sha256') and previous.get('sha256') == package['snapshot'].get('sha256'):
                package = {'snapshot': previous, 'published_at': current[1]}
        if mode == 'check':
            revision, _, _ = await dictionary.run_io(aliases.validate, package['snapshot'], package['published_at'])
            installed = current[0] if current else None
            return {'status': 'checked', 'installed_version': installed,
                    'available_version': revision, 'update_available': revision != installed}
        await self.checkpoint(job, 'installing')
        result = await dictionary.run_io(aliases.install, package['snapshot'], package['published_at'],
                                         path=target, job_id=job['id'], guard=lambda:self.guard(job))
        return {'status': result['status'], 'installed_version': result['revision'], 'available_version': result['revision']}

    async def heartbeat(self, job):
        while True:
            await asyncio.sleep(10)
            await dictionary.run_io(self.store.update, job['id'], job['owner'])

    async def _release(self, job_id, owner):
        try:
            await dictionary.run_io(self.store.release, job_id, owner)
        except sqlite3.Error as error:
            if not asyncio.current_task().cancelling():
                raise
            # Preserve cancellation so serve() cannot resume after shutdown.
            log.warning('数据任务租约将在到期后释放 error=%s', type(error).__name__)

    async def _claim(self, job_ids):
        # A lease must identify one execution, even when the same Service
        # reclaims an expired job while its previous attempt is still draining.
        owner = f'{self.owner}-{uuid.uuid4().hex}'
        claimed = None

        def claim():
            nonlocal claimed
            claimed = self.store.claim(owner, job_ids=job_ids)
            return claimed

        try:
            return await dictionary.run_io(claim)
        except asyncio.CancelledError:
            # run_io has drained SQLite's pending commit, so the worker's
            # result is final even when cancellation raced with a claim.
            if claimed is not None:
                await self._release(claimed['id'], owner)
            raise

    async def _execute(self, job):
        work = asyncio.create_task(self.perform(job))
        pulse = asyncio.create_task(self.heartbeat(job))
        try:
            done, _ = await asyncio.wait((work, pulse), return_when=asyncio.FIRST_COMPLETED)
            if work in done:
                return await work
            await pulse
            raise LeaseLost()
        finally:
            # A failing heartbeat must stop and drain the installer before
            # the retry, cleanup or handover to the next owner.
            for task in (work, pulse):
                task.cancel()
            await dictionary.wait_for_completion(asyncio.gather(work, pulse, return_exceptions=True))

    def _complete(self, job, *, result=None, error=None):
        """Drain the state commit and terminal cleanup together on cancellation."""
        job_id, owner = job['id'], job['owner']
        if error is None:
            self.store.finish(job_id, owner, result, interval_s=self.interval_s)
        else:
            code = _failure_code(error)
            retry = None
            if code in RETRYABLE and job['attempts'] < 8:
                backoff = min(21600, 60 * 2 ** job['attempts']) * random.uniform(0.8, 1.2)
                retry = max(getattr(error, 'retry_after', None) or 0, backoff)
            self.store.fail(job_id, owner, code, retry_s=retry)
            log.warning('数据任务失败 dataset=%s code=%s', job['dataset'], code)
            if retry is not None:
                return
        self._remove_artifact(job_id)

    def _remove_artifact(self, job_id):
        if len(job_id) == 32 and all(c in '0123456789abcdef' for c in job_id):
            path = self.artifacts / job_id
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)

    def _clean_artifacts(self):
        """Recover the window between committing terminal state and unlinking files."""
        if not self.artifacts.is_dir():
            return
        completed = self.store.completed_ids()
        for path in self.artifacts.iterdir():
            if path.name in completed:
                self._remove_artifact(path.name)

    async def run_one(self, job_ids=None):
        job = await self._claim(job_ids)
        if job is None:
            return None
        job_id, owner = job['id'], job['owner']
        saved = False
        try:
            try:
                result = await self._execute(job)
            except LeaseLost:
                raise
            except Exception as error:
                await dictionary.run_io(self._complete, job, error=error)
            else:
                # A failure to persist success is not an installation error.
                # Keep the job recoverable using the dictionary receipt.
                await dictionary.run_io(self._complete, job, result=result)
            saved = True
        except LeaseLost:
            pass
        finally:
            if not saved:
                await self._release(job_id, owner)
        return await dictionary.run_io(self.store.job, job_id)

    async def serve(self, automatic=()):
        try:
            await dictionary.run_io(self._clean_artifacts)
        except (OSError, sqlite3.Error) as error:
            log.warning('数据更新临时文件清理延后 error=%s', type(error).__name__)
        next_schedule = 0
        while True:
            try:
                if automatic and time.monotonic() >= next_schedule:
                    for name in automatic:
                        await dictionary.run_io(self.store.enqueue, name, due_only=True)
                    next_schedule = time.monotonic() + 60
                if not await dictionary.run_io(self.store.ready) or await self.run_one() is None:
                    await asyncio.sleep(2)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.warning('数据调度恢复等待 error=%s', type(error).__name__)
                await asyncio.sleep(10)

    def status(self):
        result = self.store.status()
        for job in result['jobs']:
            job.pop('payload', None)
        result['local_versions']={}
        for name in DATASETS:
            try:
                result['local_versions'][name]=local_version(self.target,name)
            except sqlite3.Error as error:
                result['local_versions'][name]=None
                result['local_error_code']='busy' if dictionary.is_busy(error) else 'local_invalid'
        return result
