"""Restartable update executor. Network work is outside dictionary transactions."""
import asyncio
from contextlib import closing
import hashlib
import json
import logging
from pathlib import Path
import random
import sqlite3
import shutil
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

    def checkpoint(self, job, phase, **payload):
        job['payload'].pop('progress',None)
        job['payload'].update(payload)
        self.store.update(job['id'], self.owner, phase=phase, payload=job['payload'])

    def guard(self,job):
        """Fence a stale worker immediately before the public database commits."""
        self.store.update(job['id'],self.owner)

    def progress(self,job,event):
        if time.monotonic()-job.get('_last_progress',0)<1 and event.get('stage') not in ('verify','validate'):
            return
        job['_last_progress']=time.monotonic()
        job['payload']['progress']=event
        self.store.update(job['id'],self.owner,payload=job['payload'])

    async def archive(self, job, info):
        folder = self.artifacts / job['id']
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / 'asset'
        asset = info['asset']
        valid = (path.is_file() and path.stat().st_size == asset['size']
                 and await dictionary.run_io(file_digest, path) == asset['sha256'])
        if not valid:
            self.checkpoint(job, 'downloading')
            for partial in folder.glob('.update-*.part'):
                partial.unlink(missing_ok=True)
            downloaded = await github.download(asset, folder,progress=lambda event:self.progress(job,event))
            downloaded.replace(path)
        self.checkpoint(job, 'validating')
        return path

    async def perform(self, job):
        target, dataset, mode = self.target, job['dataset'], job['mode']
        receipt = await dictionary.run_io(datasets.installed_receipt, target, job['id'])
        if receipt:
            return {'status': 'recovered', 'installed_version': local_version(target, dataset),
                    'available_version': receipt['version']}
        self.checkpoint(job, 'checking')
        if dataset in ('gtfs', 'pack'):
            updater = dictionary if dataset == 'gtfs' else data_pack
            info = job['payload'].get('info')
            if info is None:
                info = await updater.check(target)
                self.checkpoint(job, 'checking', info=info)
            available = info.get('latest_version')
            if job['payload'].get('expected_version') and available!=job['payload']['expected_version']:
                raise github.UpdateError('release_changed','数据版本已变化，请重新检查')
            if mode == 'check' or not info.get('update_available'):
                return {'status': 'checked', 'installed_version': local_version(target, dataset),
                        'available_version': available, 'update_available': info.get('update_available', False)}
            archive = await self.archive(job, info)
            if dataset == 'gtfs':
                snapshot = archive.parent / 'snapshot.db'
                # An interrupted parse can leave a partial SQLite file. Rebuild deterministically.
                snapshot.unlink(missing_ok=True)
                await dictionary.run_io(dictionary.build_feed, archive, snapshot, available,lambda event:self.progress(job,event))
                self.checkpoint(job, 'installing')
                from functools import partial
                result = await dictionary.run_io(partial(dictionary.merge, snapshot, target, job_id=job['id'],guard=lambda:self.guard(job)))
            else:
                self.checkpoint(job, 'installing')
                from functools import partial
                result = await dictionary.run_io(partial(data_pack.install_pack,archive,target,available,job['id'],guard=lambda:self.guard(job)))
            return {'status': result['status'], 'installed_version': local_version(target, dataset), 'available_version': available}
        folder = self.artifacts / job['id']
        folder.mkdir(parents=True, exist_ok=True)
        if dataset == 'stations':
            from app.data_sync import stations
            raw_path = folder / 'stations.js'
            digest = job['payload'].get('sha256')
            if not (digest and raw_path.exists() and await dictionary.run_io(file_digest, raw_path) == digest):
                self.checkpoint(job, 'downloading')
                raw = await fetch_stations()
                stations.parse(raw)
                temporary = folder / 'stations.tmp'
                temporary.write_bytes(raw); temporary.replace(raw_path)
                self.checkpoint(job, 'validating', sha256=hashlib.sha256(raw).hexdigest())
            raw = raw_path.read_bytes()
            stations.parse(raw)
            if mode == 'check':
                return {'status': 'checked', 'installed_version': local_version(target,dataset), 'available_version': hashlib.sha256(raw).hexdigest()}
            self.checkpoint(job, 'installing')
            from functools import partial
            return await dictionary.run_io(partial(stations.install,raw,target,job['id'],guard=lambda:self.guard(job)))
        from app.rail_code import dictionary as aliases
        from app.rail_code.live_12306 import fetch_live_train_prefix
        package = job['payload'].get('snapshot')
        if package is None:
            self.checkpoint(job, 'downloading')
            fetched = await fetch_live_train_prefix()
            snapshot={k:v for k,v in fetched['snapshot'].items() if k!='fetched_at'}
            package = {'snapshot': snapshot, 'published_at': fetched['fetched_at']}
            aliases.validate(package['snapshot'], package['published_at'])
            self.checkpoint(job, 'validating', snapshot=package)
        current = await dictionary.run_io(aliases.current, target)
        # The content revision must not change merely because it was checked again.
        if current:
            previous = json.loads(current[2])
            if previous.get('sha256') and previous.get('sha256') == package['snapshot'].get('sha256'):
                package = {'snapshot': previous, 'published_at': current[1]}
        revision, _, _ = aliases.validate(package['snapshot'], package['published_at'])
        if mode == 'check':
            return {'status': 'checked', 'installed_version': current[0] if current else None, 'available_version': revision}
        self.checkpoint(job, 'installing')
        from functools import partial
        result = await dictionary.run_io(partial(aliases.install, package['snapshot'], package['published_at'], path=target, job_id=job['id'],guard=lambda:self.guard(job)))
        return {'status': result['status'], 'installed_version': result['revision'], 'available_version': revision}

    async def heartbeat(self, job):
        while True:
            await asyncio.sleep(10)
            await asyncio.to_thread(self.store.update, job['id'], self.owner)

    async def run_one(self,job_ids=None):
        job = await asyncio.to_thread(self.store.claim, self.owner,job_ids=job_ids)
        if not job:
            return None
        work = asyncio.create_task(self.perform(job))
        pulse = asyncio.create_task(self.heartbeat(job))
        try:
            done, _ = await asyncio.wait((work, pulse), return_when=asyncio.FIRST_COMPLETED)
            if pulse in done:
                await pulse
                raise LeaseLost()
            result = await work
            self.store.finish(job['id'], self.owner, result, interval_s=self.interval_s)
            await dictionary.run_io(shutil.rmtree, self.artifacts/job['id'], True)
        except asyncio.CancelledError:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            self.store.release(job['id'], self.owner)
            raise
        except LeaseLost:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
        except Exception as error:
            code = error.code if isinstance(error, github.UpdateError) else 'network' if isinstance(error, httpx.HTTPError) else 'feed' if isinstance(error, (ValueError, KeyError, TypeError)) else 'internal'
            retry = None
            if code in RETRYABLE and job['attempts'] < 8:
                retry = max(getattr(error, 'retry_after', None) or 0, min(21600, 60*2**min(job['attempts'],8)) * random.uniform(0.8,1.2))
            self.store.fail(job['id'], self.owner, code, retry_s=retry)
            if retry is None:
                await dictionary.run_io(shutil.rmtree, self.artifacts/job['id'], True)
            log.warning('数据任务失败 dataset=%s code=%s', job['dataset'], code)
        finally:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)
        return self.store.job(job['id'])

    async def serve(self, automatic=()):
        while True:
            try:
                for name in automatic:
                    self.store.enqueue(name, due_only=True)
                result = await self.run_one()
                if result is None:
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
            except sqlite3.Error:
                result['local_versions'][name]=None
                result['local_error_code']='local_invalid'
        return result
