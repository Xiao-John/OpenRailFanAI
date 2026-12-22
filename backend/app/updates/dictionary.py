"""Independent GTFS refresh; software bundles merge by data age, not APK age."""
from __future__ import annotations

import asyncio
from contextlib import closing
from contextvars import copy_context
import csv
from datetime import datetime, timezone
from functools import partial
import io
import itertools
import math
from pathlib import Path
import re
import sqlite3
import threading
import os
import tempfile
import zipfile

from app.updates import datasets, github, service_calendar
from app.data import emu_archive
from app.data import photo_spots as photos
from app.data import rail_graph
from app.data import photo_annotations
from app.updates.dictionary_schema import SCHEMA
from app.rail_code import dictionary as rail_aliases

LOCK=threading.Lock()
LIMIT=160*1024*1024
SHAPES_LIMIT=512*1024*1024
EXPANDED_LIMIT=256*1024*1024
GTFS_TABLES=('g_stop','g_trip','g_stop_time')


def is_busy(error: sqlite3.Error) -> bool:
    """SQLite extended result codes share the primary code in their low byte."""
    code = getattr(error, 'sqlite_errorcode', None)
    if code is not None:
        return (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return isinstance(error, sqlite3.OperationalError) and str(error) in (
        'database is locked', 'database table is locked', 'database is busy')


def backup(target):
    """Called while holding the target's write reservation; retain two committed copies."""
    if not target.stat().st_size:
        # SQLite creates an empty file before a first installation commits.
        # A failed first attempt must not rotate a useful backup out of place.
        return
    current=target.with_name(target.stem+'.update-backup.db')
    previous=target.with_name(target.stem+'.update-backup-previous.db')
    fd, raw=tempfile.mkstemp(prefix='.dict-backup-',suffix='.db',dir=target.parent)
    os.close(fd)
    temporary=Path(raw)
    try:
        with closing(sqlite3.connect(target.resolve().as_uri()+'?mode=ro',uri=True)) as origin, closing(sqlite3.connect(temporary)) as saved:
            origin.backup(saved)
        if current.exists():
            os.replace(current,previous)
        os.replace(temporary,current)
    finally:
        temporary.unlink(missing_ok=True)


def tag_key(tag):
    match=re.fullmatch(r'gtfs-(\d{8})-(\d{6})',str(tag or ''))
    if not match:return None
    try:datetime.strptime(''.join(match.groups()),'%Y%m%d%H%M%S')
    except ValueError:return None
    return ''.join(match.groups())


def local(path: Path) -> dict:
    if not path.exists() or not path.stat().st_size:
        return {'available':False,'version':None,'pulled_at':None}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
            conn.execute('BEGIN')
            meta=dict(conn.execute('SELECT key,value FROM meta'))
            counts={name:conn.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0] for name in GTFS_TABLES}
            photo_info = {'available':False,'version':None,'schema_version':None,'documents':0,'scopes':0}
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='photo_spot_doc'").fetchone():
                docs, scopes = conn.execute('SELECT COUNT(*),COUNT(DISTINCT scope) FROM photo_spot_doc').fetchone()
                photo_info.update(available=bool(docs or meta.get(photos.VERSION_KEY)),
                                  version=meta.get(photos.VERSION_KEY),
                                  schema_version=meta.get(photos.SCHEMA_KEY),documents=docs,scopes=scopes)
        return {'available':True,'version':meta.get('gtfs_tag'),'pulled_at':meta.get('gtfs_pulled_at'),'counts':counts,'photo_spots':photo_info}
    except sqlite3.Error as error:
        if is_busy(error):
            raise github.UpdateError('busy', '词典正在使用，请稍后重试') from None
        raise github.UpdateError('local_invalid','本地词典格式无效，未覆盖原文件') from None


async def check(path: Path) -> dict:
    current=await run_io(local, path)
    release=await github.metadata(github.DICT_REPO)
    if not isinstance(release,dict):raise github.UpdateError('metadata','词典发布信息格式无效')
    tag=release.get('tag_name');key=tag_key(tag)
    if not key or release.get('draft') or release.get('prerelease'):
        raise github.UpdateError('release','词典发布版本无效')
    raw=next((a for a in release.get('assets',[]) if a.get('name')=='output_gtfs.zip'),None)
    if not raw:raise github.UpdateError('asset_missing','词典发布缺少GTFS更新包')
    asset=github.asset_info(raw,github.DICT_REPO,tag,LIMIT)
    old=tag_key(current['version'])
    return {'component':'dictionary','status':'ok','current':current,'latest_version':tag,
            'update_available':not old or key>old,'asset':asset,
            'release_url':f'https://github.com/{github.DICT_REPO}/releases/tag/{tag}',
            'scope':'gtfs','preserved':['line_master','line_station','station_profile','published_fare','rail_lore',*photos.TABLES,*rail_graph.TABLES,*emu_archive.TABLES]}


def _replace_tables(conn,source,tables):
    for table in tables:
        columns=[r[1] for r in conn.execute(f'PRAGMA table_info({table})')]
        if not columns:raise github.UpdateError('schema','词典缺少必要数据表')
        conn.execute(f'DELETE FROM {table}')
        source_columns={r[1] for r in source.execute(f'PRAGMA table_info({table})')}
        missing=set(columns)-source_columns
        if missing and not (table=='photo_spot_doc' and missing=={'content_hash'}):
            raise github.UpdateError('schema','词典缺少必要数据列')
        projection=','.join(c if c in source_columns else f'NULL AS {c}' for c in columns)
        values=source.execute(f'SELECT {projection} FROM {table}')
        conn.executemany(f'INSERT INTO {table}({",".join(columns)}) VALUES({",".join("?" for _ in columns)})',values)


def _number(value):
    if not value:return None
    number=float(value)
    if not math.isfinite(number):raise ValueError('nonfinite GTFS value')
    return number


def _validate(conn):
    service_calendar.available(conn)
    if any(not conn.execute(f'SELECT 1 FROM {t} LIMIT 1').fetchone() for t in GTFS_TABLES):
        raise github.UpdateError('empty_feed','词典更新包缺少必要记录')
    if not conn.execute('SELECT 1 FROM g_trip WHERE is_dummy=0 LIMIT 1').fetchone():
        raise github.UpdateError('empty_feed','词典没有有效车次')
    if conn.execute('SELECT 1 FROM g_stop_time st LEFT JOIN g_trip t ON t.trip_id=st.trip_id LEFT JOIN g_stop s ON s.stop_id=st.stop_id WHERE t.trip_id IS NULL OR s.stop_id IS NULL LIMIT 1').fetchone():
        raise github.UpdateError('references','词典存在无效车站或车次引用')
    if conn.execute('PRAGMA quick_check').fetchone()[0]!='ok':
        raise github.UpdateError('integrity','词典完整性检查失败')


def build_feed(archive: Path, output: Path, tag: str, progress=None):
    if not tag_key(tag):raise github.UpdateError('release','词典版本无效')
    try:
        with zipfile.ZipFile(archive) as z, closing(sqlite3.connect(output)) as conn, conn:
            entries=z.infolist()
            # National geometry is a separate optional layer. Dictionary imports
            # never inflate it, even when it shares the timetable archive.
            shapes=[e for e in entries if e.filename=='shapes.txt']
            if (len(entries)>100 or len(shapes)>1 or any(e.file_size>SHAPES_LIMIT for e in shapes)
                    or sum(e.file_size for e in entries if e.filename!='shapes.txt')>EXPANDED_LIMIT):
                raise github.UpdateError('expanded_size','词典解压大小超出范围')
            required=('stops.txt','trips.txt','stop_times.txt')
            if any(z.namelist().count(name)!=1 for name in required):
                raise github.UpdateError('feed','词典更新包缺少或重复GTFS文件')
            conn.executescript(SCHEMA)
            specs=[('stops.txt','g_stop',lambda r:(r['stop_id'],r['stop_name'],_number(r.get('stop_lat')),_number(r.get('stop_lon')))),
                   ('trips.txt','g_trip',lambda r:(r['trip_id'],r.get('route_id',''),r.get('trip_short_name',''),int(r['trip_id'].startswith('DUMMY')))),
                   ('stop_times.txt','g_stop_time',lambda r:(r['trip_id'],int(r['stop_sequence']),r['stop_id'],r.get('arrival_time',''),r.get('departure_time',''),_number(r.get('shape_dist_traveled'))))]
            for name,table,convert in specs:
                processed=0
                if progress:progress({'stage':'import','table':table,'completed':0,'unit':'records'})
                with z.open(name) as raw:
                    rows=(convert(r) for r in csv.DictReader(io.TextIOWrapper(raw,encoding='utf-8-sig')))
                    count=4 if table in ('g_stop','g_trip') else 6
                    while batch:=list(itertools.islice(rows,1000)):
                        conn.executemany(f'INSERT INTO {table} VALUES({",".join("?" for _ in range(count))})',batch)
                        processed+=len(batch)
                        if progress:progress({'stage':'import','table':table,'completed':processed,'unit':'records'})
            service_calendar.import_calendar(z, conn)
            if 'rail_code_aliases.json' in z.namelist():
                import json
                if z.namelist().count('rail_code_aliases.json')!=1 or z.getinfo('rail_code_aliases.json').file_size>rail_aliases.MAX_BYTES:
                    raise github.UpdateError('rail_code','新旧号对照附件大小或数量无效')
                alias_package=json.loads(z.read('rail_code_aliases.json'))
                rail_aliases.write(conn,alias_package['snapshot'],alias_package['published_at'])
            if progress:progress({'stage':'validate'})
            _validate(conn)
            conn.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)',
                             [('gtfs_tag',tag),('gtfs_pulled_at',datetime.now(timezone.utc).isoformat())])
    except github.UpdateError:raise
    except (sqlite3.Error,zipfile.BadZipFile,KeyError,TypeError,AttributeError,ValueError,UnicodeError,RuntimeError,csv.Error,OSError,OverflowError,NotImplementedError):
        raise github.UpdateError('feed','词典更新包格式无效，原词典保持不变') from None


def merge(snapshot: Path, target: Path, *, bundled=False, pack_version=None, job_id=None, guard=None) -> dict:
    """Commit all replacements in one SQLite transaction; preserve local caches."""
    if not LOCK.acquire(blocking=False):raise github.UpdateError('busy','已有词典更新正在执行')
    try:
        with closing(sqlite3.connect(snapshot.resolve().as_uri()+'?mode=ro',uri=True)) as source:
            # Validation, metadata and all copied tables must see one revision.
            source.execute('BEGIN')
            _validate(source);new_meta=dict(source.execute('SELECT key,value FROM meta'))
            if not tag_key(new_meta.get('gtfs_tag')):raise github.UpdateError('release','包内词典版本无效')
            target.parent.mkdir(parents=True,exist_ok=True)
            with closing(sqlite3.connect(target,timeout=10)) as conn, conn:
                conn.executescript("BEGIN IMMEDIATE;\n"+SCHEMA)
                photos.migrate(conn)
                old_meta=dict(conn.execute('SELECT key,value FROM meta'))
                tables=[];meta=[]
                if (tag_key(old_meta.get('gtfs_tag')) or '')<tag_key(new_meta['gtfs_tag']):
                    tables.extend(GTFS_TABLES);meta.extend((k,new_meta[k]) for k in ('gtfs_tag','gtfs_pulled_at') if k in new_meta)
                    if service_calendar.available(source):
                        tables.extend(service_calendar.TABLES)
                    else:
                        for table in service_calendar.TABLES:
                            conn.execute(f'DELETE FROM {table}')
                # A software bundle may also refresh its line summary, never local detail caches.
                if bundled and datasets.newer(new_meta, old_meta, 'lines_pulled_at'):
                    tables.append('line_master');meta.append(('lines_pulled_at',new_meta['lines_pulled_at']))
                if bundled and datasets.newer(new_meta, old_meta, 'published_fares_pulled_at'):
                    exists = source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='published_fare'").fetchone()
                    if exists:
                        tables.append('published_fare')
                        meta.append(('published_fares_pulled_at',new_meta['published_fares_pulled_at']))
                if bundled:
                    if new_meta.get(photos.SCHEMA_KEY, '1') != '1':
                        raise github.UpdateError('schema','机位词典结构版本不受支持')
                    try:
                        incoming=photos.revision(source,new_meta)
                        existing=photos.revision(conn,old_meta)
                    except ValueError:
                        raise github.UpdateError('version','机位词典数据版本无效，未覆盖原数据') from None
                    if incoming and (not existing or incoming>existing):
                        present={r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        if 'photo_spot_doc' not in present or (new_meta.get(photos.VERSION_KEY) and not set(photos.TABLES)<=present):
                            raise github.UpdateError('schema','机位词典缺少必要数据表')
                        tables.extend(t for t in photos.TABLES if t in present)
                        optional=set(photo_annotations.TABLES)&present
                        if optional and optional!=set(photo_annotations.TABLES):
                            raise github.UpdateError('schema','机位标注索引数据表不完整')
                        has_annotations=bool(optional and source.execute('SELECT COUNT(*) FROM photo_annotation_doc').fetchone()[0])
                        if has_annotations:
                            tables.extend(photo_annotations.TABLES)
                        else:
                            # A newer legacy bundle invalidates annotations rather than retaining stale facts.
                            for table in photo_annotations.TABLES:
                                conn.execute(f'DELETE FROM {table}')
                        meta.extend([(photos.VERSION_KEY,incoming.isoformat()),(photos.SCHEMA_KEY,'1')])
                incoming_aliases=rail_aliases.read(source)
                if incoming_aliases:
                    import json
                    revision,stamp,payload=rail_aliases.validate(json.loads(incoming_aliases[2]),incoming_aliases[1])
                    if revision!=incoming_aliases[0]:
                        raise github.UpdateError('rail_code','新旧号对照摘要不匹配')
                    old_aliases=rail_aliases.read(conn)
                    if old_aliases and stamp==old_aliases[1] and revision!=old_aliases[0]:
                        raise github.UpdateError('rail_code','同版本对照内容冲突')
                    if not old_aliases or stamp>old_aliases[1]:
                        tables.append(rail_aliases.TABLE)
                if bundled:
                    extra, extra_meta = datasets.plan(source, conn, new_meta, old_meta)
                    # Cleaned spots carry a revision independent from raw documents.
                    if old_meta.get('photo_spot_clean_imported_at') and not datasets.newer(new_meta, old_meta, 'photo_spot_clean_imported_at'):
                        tables = [t for t in tables if t != 'photo_spot_clean']
                    tables.extend(extra)
                    meta.extend(extra_meta)
                tables = list(dict.fromkeys(tables))
                if pack_version:
                    from app.updates.data_pack import pack_tag_key
                    if (pack_tag_key(pack_version) or (0,0)) > (pack_tag_key(old_meta.get('data_pack_version')) or (0,0)):
                        meta.append(('data_pack_version',pack_version))
                if not tables and all(key == 'station_lookup_pulled_at' for key, _ in meta):
                    # An identical station feed advances the last observation,
                    # without rotating content backups or the cache generation.
                    if meta:
                        conn.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)', meta)
                        if guard:
                            guard()
                    return {'status':'unchanged','current':local(target)}
                backup(target)
                _replace_tables(conn,source,tables)
                if bundled:
                    tables.extend(datasets.merge_details(source,conn,new_meta,old_meta))
                conn.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)',meta)
                _validate(conn)
                datasets.receipt(conn,job_id,'pack' if pack_version else 'gtfs',pack_version or new_meta['gtfs_tag'],changed=bool(tables or meta))
                if guard:
                    guard()
        rail_graph.invalidate_cache()
        return {'status':'updated','current':local(target),'updated_tables':tables}
    except github.UpdateError:raise
    except (ValueError,KeyError,TypeError):raise github.UpdateError('rail_code','对照快照格式无效，事务已回滚') from None
    except sqlite3.Error as error:
        if is_busy(error):
            raise github.UpdateError('busy', '词典正在使用，请稍后重试') from None
        raise github.UpdateError('database','词典提交失败，数据库事务已回滚') from None
    finally:LOCK.release()


def sync_bundled(snapshot: Path, target: Path) -> dict:
    if not snapshot.is_file():return {'status':'not_bundled'}
    if snapshot.resolve()==target.resolve():raise github.UpdateError('path','包内词典与运行词典必须分开存放')
    return merge(snapshot,target,bundled=True)


async def wait_for_completion(worker: asyncio.Future):
    """Keep the worker alive until cleanup is safe, even on repeated cancellation."""
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        from anyio import CancelScope

        # Starlette may keep cancelling at every await. Also shield each wait
        # from independent Task.cancel() calls during application shutdown.
        with CancelScope(shield=True):
            settled = asyncio.gather(worker, return_exceptions=True)
            while not settled.done():
                try:
                    await asyncio.shield(settled)
                except asyncio.CancelledError:
                    continue
        raise


async def run_io(function, *args, **kwargs):
    """Drain a local worker before callers remove files or release an update lease."""
    # Keep the context propagation of to_thread. An executor future also
    # survives shutdown cancelling every asyncio Task, including child tasks.
    call = partial(copy_context().run, function, *args, **kwargs)
    worker = asyncio.get_running_loop().run_in_executor(None, call)
    return await wait_for_completion(worker)
