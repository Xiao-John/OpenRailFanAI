"""Validated 12306 station snapshots in the writable dictionary, with bundle fallback."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import re
import sqlite3

from app.updates import datasets, dictionary, github

URL = 'https://kyfw.12306.cn/otn/resources/js/framework/station_name.js'
MAX_BYTES = 2 * 1024 * 1024


def parse(raw):
    if len(raw) > MAX_BYTES:
        raise github.UpdateError('size', '站名表体积超过上限')
    text = raw.decode('utf-8-sig')
    match = re.search(r"(?:var\s+)?station_names\s*=\s*'([^']+)'", text)
    if not match:
        raise github.UpdateError('feed', '站名表格式无效')
    rows, names, codes = [], set(), set()
    for value in match[1].split('@'):
        if not value:
            continue
        parts = value.split('|')
        if len(parts) < 8:
            raise github.UpdateError('feed', '站名表字段不完整')
        name, code, pinyin, short, num, city = parts[1], parts[2], parts[3], parts[4], parts[5], parts[7]
        if (not name or len(name)>100 or not re.fullmatch('[A-Z]{3}', code)
                or not pinyin.isascii() or not pinyin.isalpha() or not short.isascii() or not short.isalpha()
                or not num.isdigit() or name in names or code in codes):
            raise github.UpdateError('feed', '站名表记录或唯一性无效')
        names.add(name); codes.add(code)
        rows.append((name, code, pinyin, short, int(num), city))
    if not 1000 <= len(rows) <= 50000:
        raise github.UpdateError('empty_feed', '站名表记录数异常')
    return rows


def install(raw, path, job_id=None,guard=None):
    rows = parse(raw)
    digest = hashlib.sha256(raw).hexdigest()
    if not dictionary.LOCK.acquire(blocking=False):
        raise github.UpdateError('busy', '已有词典更新正在执行')
    try:
        from app.updates.dictionary_schema import SCHEMA
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=10)) as conn, conn:
            conn.executescript('BEGIN IMMEDIATE;\n'+SCHEMA)
            dictionary.backup(path)
            old = dict(conn.execute('SELECT key,value FROM meta'))
            changed = old.get('station_lookup_sha256') != digest
            if changed:
                conn.execute('DELETE FROM station_lookup')
                conn.executemany('INSERT INTO station_lookup VALUES(?,?,?,?,?,?)', rows)
                conn.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)', [
                    ('station_lookup_sha256', digest),
                    ('station_lookup_pulled_at', datetime.now(timezone.utc).isoformat()),
                ])
            datasets.receipt(conn, job_id, 'stations', digest,changed=changed)
            if guard:
                guard()
        return {'status': 'updated' if changed else 'unchanged', 'installed_version': digest, 'available_version': digest, 'records': len(rows)}
    finally:
        dictionary.LOCK.release()


_STAMP = None
_REVISION = None


def load_into_mcp():
    """Load only committed rows; prepare a complete replacement before publishing it."""
    global _STAMP, _REVISION
    from app.data.dict import db_path
    path = db_path()
    try:
        info = path.stat()
    except FileNotFoundError:
        return False
    wal = path.with_name(path.name+'-wal')
    try:
        wi = wal.stat(); wal_stamp = (wi.st_mtime_ns, wi.st_size)
    except FileNotFoundError:
        wal_stamp = None
    current = (str(path), info.st_ino, info.st_mtime_ns, info.st_size, wal_stamp)
    if current == _STAMP:
        return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='station_lookup'").fetchone():
                _STAMP = current
                return False
            revision = conn.execute("SELECT value FROM meta WHERE key='station_lookup_sha256'").fetchone()
            if not revision or revision[0] == _REVISION:
                _STAMP = current
                return False
            rows = conn.execute('SELECT name,code,pinyin,py_short,num,city FROM station_lookup').fetchall()
    except sqlite3.Error:
        return False
    if not rows:
        return False
    from mcp_12306.services.station_service import Station
    from mcp_12306.services import ticket_service as ts
    records = [Station(r[0], r[1], r[2], r[3], str(r[4]), r[5]) for r in rows]
    ts.station_service.stations = records
    from app.tools import _rt12306 as rt, station_lookup
    rt._ALL_STATIONS_CACHE = {}
    rt._STATION_NAME_SET = set()
    station_lookup._PY_INDEX.clear()
    station_lookup._PY_INDEX_READY = False
    _STAMP, _REVISION = current, revision[0]
    return True
