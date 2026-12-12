"""Versioned alias snapshots embedded in the existing local dictionary transaction."""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
from contextlib import closing
import sqlite3
from app.data.dict import db_path

TABLE='rail_code_snapshot'
SCHEMA='CREATE TABLE IF NOT EXISTS rail_code_snapshot (id INTEGER PRIMARY KEY CHECK(id=1), revision TEXT NOT NULL, published_at TEXT NOT NULL, payload TEXT NOT NULL);'
MAX_BYTES=4*1024*1024


def validate(snapshot, published_at):
    from app.rail_code.lookup import AliasIndex
    if not isinstance(snapshot,dict): raise ValueError('对照快照格式无效')
    try:
        # Missing dates must never fall through to service_day(None)'s today default.
        phases = [snapshot, *snapshot.get('phases', [])]
        for phase in phases:
            effective = phase['effective_origin_date']
            if not isinstance(effective, str) or date.fromisoformat(effective).isoformat() != effective:
                raise ValueError('对照生效日期须为明确 ISO 日期')
            if not isinstance(phase['rows'], list):
                raise ValueError('对照记录须为数组')
        payload=json.dumps(snapshot,ensure_ascii=False,separators=(',',':'),allow_nan=False)
        if len(payload.encode('utf-8'))>MAX_BYTES: raise ValueError('对照快照超过4 MiB')
        stamp=datetime.fromisoformat(published_at.replace('Z','+00:00'))
        if stamp.tzinfo is None: raise ValueError('对照版本时间须包含时区')
        normalized=stamp.astimezone(timezone.utc).isoformat()
        index=AliasIndex(payload.encode('utf-8'))
    except (KeyError, TypeError, AttributeError, OverflowError, RecursionError) as error:
        raise ValueError('对照快照字段格式无效') from error
    if not index.rows or len(index.rows)>50000: raise ValueError('对照快照记录数无效')
    return index.revision,normalized,payload


def read(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(TABLE,)).fetchone(): return None
    row=conn.execute('SELECT revision,published_at,payload FROM rail_code_snapshot WHERE id=1').fetchone()
    return row


def write(conn,snapshot,published_at):
    return _write_validated(conn, *validate(snapshot, published_at))


def _write_validated(conn, revision, stamp, payload, *, backup_path=None):
    conn.execute(SCHEMA)
    old=read(conn)
    if old and stamp<old[1]: raise ValueError('对照快照早于当前版本')
    if old and stamp==old[1]:
        if revision!=old[0]: raise ValueError('同一版本时间的对照内容冲突')
        return False
    if backup_path is not None:
        from app.updates.dictionary import backup
        backup(backup_path)
    conn.execute('INSERT OR REPLACE INTO rail_code_snapshot VALUES(1,?,?,?)',(revision,stamp,payload))
    return True


def install(snapshot,published_at,path=None,job_id=None,guard=None):
    from app.updates.dictionary import LOCK
    if not LOCK.acquire(blocking=False):
        if job_id:
            from app.updates.github import UpdateError
            raise UpdateError('busy', '已有词典更新正在执行')
        raise ValueError('已有词典更新正在执行')
    try:
        target=path or db_path()
        # Validate completely before creating any database file.
        revision, stamp, payload = validate(snapshot, published_at)
        target.parent.mkdir(parents=True,exist_ok=True)
        from app.updates.dictionary_schema import SCHEMA as DICTIONARY_SCHEMA
        with closing(sqlite3.connect(target,timeout=10)) as conn,conn:
            conn.executescript("BEGIN IMMEDIATE;\n"+DICTIONARY_SCHEMA)
            changed = _write_validated(conn, revision, stamp, payload, backup_path=target)
            if changed:
                from app.updates.datasets import receipt
                receipt(conn, job_id, 'rail_code', revision)
            if guard:
                guard()
        return {'status':'updated' if changed else 'unchanged','revision':revision}
    finally: LOCK.release()


def current(path=None):
    target=path or db_path()
    if not target.exists(): return None
    try:
        with closing(sqlite3.connect(f'file:{target}?mode=ro',uri=True)) as conn:
            row=read(conn)
        if row:
            if len(row[2].encode('utf-8'))>MAX_BYTES: raise ValueError('快照过大')
            revision,stamp,payload=validate(json.loads(row[2]),row[1])
            if revision!=row[0]: raise ValueError('对照摘要不匹配')
            return revision,stamp,payload
    except (sqlite3.Error,ValueError,TypeError,KeyError):
        return None
    return None
