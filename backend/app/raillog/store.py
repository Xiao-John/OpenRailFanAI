"""Small transactional SQLite journal. Decimal distances are stored as text."""
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import csv
import io
import json
from pathlib import Path
import re
import sqlite3
from functools import lru_cache
from uuid import uuid4

from .context import validate_session

ENTRY_FIELDS = {'date', 'train_code', 'from_station', 'to_station', 'emu_no', 'emu_model', 'mileage_km', 'line', 'notes'}
FAVORITE_FIELDS = {'kind', 'target', 'label', 'notes'}
OPERATIONS = ('create', 'update', 'delete', 'favorite_add', 'favorite_update', 'favorite_delete')


class Conflict(ValueError):
    pass


def validate_fields(fields, favorite=False, partial=False):
    allowed = FAVORITE_FIELDS if favorite else ENTRY_FIELDS
    if not isinstance(fields, dict) or set(fields) - allowed:
        raise ValueError('记录字段不受支持')
    result = dict(fields)
    required = {'kind', 'target'} if favorite else {'date', 'train_code', 'from_station', 'to_station'}
    if not partial and any(not result.get(k) for k in required):
        raise ValueError('请补全必填记录字段')
    for key, value in result.items():
        if key == 'mileage_km':
            if value is None or value == '':
                result[key] = None
                continue
            if isinstance(value, bool):
                raise ValueError('里程必须为非负数')
            try:
                number = Decimal(str(value))
            except InvalidOperation:
                raise ValueError('里程格式无效') from None
            if not number.is_finite() or number < 0 or number > 1000000 or number.as_tuple().exponent < -3:
                raise ValueError('里程须在 0 至 1000000 公里之间，最多三位小数')
            result[key] = format(number, 'f')
            continue
        if value is None and key not in required:
            result[key] = ''
            continue
        if not isinstance(value, str) or len(value) > (4000 if key == 'notes' else 200) or any(ord(c) < 32 and c not in '\n\t' for c in value):
            raise ValueError('记录文本格式无效')
        result[key] = value.strip()
        if key in required and not result[key]:
            raise ValueError('必填字段不能为空')
    if 'date' in result:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', result['date']):
            raise ValueError('日期须为 YYYY-MM-DD')
        date.fromisoformat(result['date'])
    if 'train_code' in result:
        result['train_code'] = result['train_code'].upper()
        if not re.fullmatch(r'[A-Z]?\d{1,6}(?:/[A-Z]?\d{1,6})*', result['train_code']):
            raise ValueError('车次格式无效')
    return result


def get_store():
    from app.config import get_settings
    from app.data.dict import db_path
    configured = getattr(get_settings(), 'raillog_path', '')
    path = (Path(configured) if configured else db_path().parent / 'raillog.db').resolve()
    try:
        info = path.stat()
        identity = (info.st_dev, info.st_ino)
    except FileNotFoundError:
        return Store(path)
    return _cached_store(str(path), identity)


@lru_cache(maxsize=8)
def _cached_store(path, identity):
    # Cache initialized handles, never connections; each operation owns its transaction.
    return Store(path)


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version == 2:
                return
            if version not in (0, 1):
                raise ValueError('RailLog 数据库版本不受支持')
            db.execute('BEGIN IMMEDIATE')
            # A second process may have completed the migration while we waited.
            if db.execute('PRAGMA user_version').fetchone()[0] == 2:
                return
            db.execute('CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, collection TEXT NOT NULL, payload TEXT NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS records_collection ON records(collection)')
            db.execute('CREATE TABLE IF NOT EXISTS drafts (id TEXT PRIMARY KEY, session TEXT NOT NULL, operation TEXT NOT NULL, target_id TEXT, fields TEXT NOT NULL, revision INTEGER, result TEXT, created_at TEXT NOT NULL)')
            db.execute('CREATE TABLE record_search (id TEXT PRIMARY KEY, collection TEXT NOT NULL, day TEXT NOT NULL, train_code TEXT, from_station TEXT, to_station TEXT, emu_no TEXT, emu_model TEXT, mileage_km TEXT, line TEXT, created_at TEXT NOT NULL)')
            for row in db.execute('SELECT * FROM records'):
                self._index_record(db, row['id'], row['collection'], json.loads(row['payload']), row['created_at'])
            for name, prefix in [('page', ''), ('train', 'train_code,'), ('origin', 'from_station,'), ('destination', 'to_station,'), ('unit', 'emu_no,'), ('model', 'emu_model,')]:
                db.execute(f'CREATE INDEX record_search_{name} ON record_search(collection,{prefix}day DESC,created_at DESC,id)')
            db.execute('PRAGMA user_version=2')

    @staticmethod
    def _index_record(db, identifier, collection, fields, created_at):
        db.execute('INSERT OR REPLACE INTO record_search VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (identifier, collection, fields.get('date', ''), fields.get('train_code'),
                    fields.get('from_station'), fields.get('to_station'), fields.get('emu_no'),
                    fields.get('emu_model'), fields.get('mileage_km'), fields.get('line'), created_at))

    @contextmanager
    def connection(self):
        db = sqlite3.connect(str(self.path), timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def record(row):
        return {**json.loads(row['payload']), 'id': row['id'], 'revision': row['revision'],
                'created_at': row['created_at'], 'updated_at': row['updated_at']}

    def query(self, collection='entries', filter_date=None, filter_train=None, filter_station=None,
              filter_emu=None, limit=100, offset=0):
        if collection not in ('entries', 'favorites') or type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError('查询范围无效')
        if filter_date:
            validate_fields({'date': filter_date}, partial=True)
        conditions = ['s.collection=?']
        parameters = [collection]
        for column, value in [('day', filter_date), ('train_code', filter_train.upper() if filter_train else None)]:
            if value:
                conditions.append(f's.{column}=?')
                parameters.append(value)
        for value, columns in [(filter_station, ('from_station', 'to_station')), (filter_emu, ('emu_no', 'emu_model'))]:
            if value:
                conditions.append('s.id IN (SELECT id FROM record_search WHERE collection=? AND '+columns[0]+'=? UNION SELECT id FROM record_search WHERE collection=? AND '+columns[1]+'=?)')
                parameters.extend([collection, value, collection, value])
        where = ' AND '.join(conditions)
        with self.connection() as db:
            # Count and page share one read snapshot under concurrent confirmations.
            db.execute('BEGIN')
            total = db.execute('SELECT COUNT(*) FROM record_search s WHERE '+where, parameters).fetchone()[0]
            rows = [self.record(row) for row in db.execute(
                'SELECT r.* FROM record_search s JOIN records r ON r.id=s.id WHERE '+where+
                ' ORDER BY s.day DESC,s.created_at DESC,s.id LIMIT ? OFFSET ?', parameters+[limit, offset])]
        return {'collection': collection, 'total': total, 'items': rows, 'offset': offset, 'limit': limit}

    def propose(self, session, operation='create', entry_id=None, fields=None):
        session = validate_session(session)
        if operation not in OPERATIONS:
            raise ValueError('操作不受支持')
        favorite = operation.startswith('favorite_')
        deleting = operation in ('delete', 'favorite_delete')
        creating = operation in ('create', 'favorite_add')
        fields = validate_fields(fields or {}, favorite, partial=not creating)
        if deleting and fields:
            raise ValueError('删除草稿不可包含修改字段')
        if creating and entry_id:
            raise ValueError('新增草稿不可指定已有记录')
        with self.connection() as db:
            revision = None
            if not creating:
                row = db.execute('SELECT * FROM records WHERE id=? AND collection=?', (entry_id, 'favorites' if favorite else 'entries')).fetchone()
                if row is None:
                    raise KeyError('记录不存在')
                revision = row['revision']
                if not deleting:
                    fields = validate_fields({**json.loads(row['payload']), **fields}, favorite)
            identifier = uuid4().hex
            db.execute('INSERT INTO drafts VALUES (?,?,?,?,?,?,NULL,?)', (identifier, session, operation, entry_id, json.dumps(fields, ensure_ascii=False), revision, datetime.now(timezone.utc).isoformat()))
        return {'draft_id': identifier, 'operation': operation, 'entry_id': entry_id, 'fields': fields,
                'status': 'pending_confirmation', 'editable_fields': sorted(FAVORITE_FIELDS if favorite else ENTRY_FIELDS) if not deleting else []}

    def confirm(self, session, draft_id, confirmed, edits=None):
        validate_session(session)
        if confirmed is not True:
            raise ValueError('请明确确认后保存')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            draft = db.execute('SELECT * FROM drafts WHERE id=? AND session=?', (draft_id, session)).fetchone()
            if draft is None:
                raise KeyError('草稿不存在或不属于当前会话')
            if draft['result'] is not None:
                return json.loads(draft['result'])
            operation = draft['operation']
            favorite = operation.startswith('favorite_')
            deleting = operation in ('delete', 'favorite_delete')
            creating = operation in ('create', 'favorite_add')
            if deleting and edits:
                raise ValueError('删除确认不可包含修改字段')
            fields = json.loads(draft['fields'])
            if not deleting:
                fields = validate_fields({**fields, **validate_fields(edits or {}, favorite, partial=True)}, favorite)
            identifier = draft['target_id'] or uuid4().hex
            now = datetime.now(timezone.utc).isoformat()
            if not creating:
                row = db.execute('SELECT * FROM records WHERE id=?', (identifier,)).fetchone()
                if row is None or row['revision'] != draft['revision']:
                    raise Conflict('记录已变化，请重新创建草稿')
            if deleting:
                db.execute('DELETE FROM records WHERE id=?', (identifier,))
                db.execute('DELETE FROM record_search WHERE id=?', (identifier,))
                result = {'status': 'deleted', 'id': identifier}
            else:
                revision = 1 if creating else draft['revision'] + 1
                created = now if creating else row['created_at']
                db.execute('INSERT OR REPLACE INTO records VALUES (?,?,?,?,?,?)', (identifier, 'favorites' if favorite else 'entries', json.dumps(fields, ensure_ascii=False), revision, created, now))
                self._index_record(db, identifier, 'favorites' if favorite else 'entries', fields, created)
                result = {'status': 'saved', 'record': {**fields, 'id': identifier, 'revision': revision, 'created_at': created, 'updated_at': now}}
            db.execute('UPDATE drafts SET result=? WHERE id=?', (json.dumps(result, ensure_ascii=False), draft_id))
            return result

    def all_records(self, collection='entries'):
        if collection not in ('entries', 'favorites'):
            raise ValueError('记录类别无效')
        with self.connection() as db:
            return [self.record(r) for r in db.execute('SELECT * FROM records WHERE collection=? ORDER BY created_at,id', (collection,))]

    def stats(self, group_by='year'):
        if group_by not in ('year', 'emu_model', 'station', 'line'):
            raise ValueError('统计维度无效')
        def empty():
            return [0, Decimal(0), 0]
        def add(bucket, distance):
            bucket[0] += 1
            if distance is not None:
                bucket[1] += distance
                bucket[2] += 1
        def summary(bucket):
            count, distance, known = bucket
            return {'trip_count': count, 'mileage_km': format(distance, 'f'), 'mileage_known_count': known, 'mileage_missing_count': count-known}
        total, groups = empty(), {}
        stations, units, models = set(), set(), set()
        with self.connection() as db:
            for row in db.execute("SELECT day,from_station,to_station,emu_no,emu_model,mileage_km,line FROM record_search WHERE collection='entries'"):
                distance = Decimal(row['mileage_km']) if row['mileage_km'] is not None else None
                add(total, distance)
                endpoints = {row['from_station'], row['to_station']}
                stations.update(endpoints)
                if row['emu_no']: units.add(row['emu_no'])
                if row['emu_model']: models.add(row['emu_model'])
                keys = endpoints if group_by == 'station' else {row['day'][:4] if group_by == 'year' else row[group_by] or '未记录'}
                for key in keys:
                    add(groups.setdefault(key, empty()), distance)
        return {**summary(total), 'group_by': group_by, 'groups': [{'key': k, **summary(v)} for k, v in sorted(groups.items())],
                'station_group_overlap': group_by == 'station', 'station_scope': 'recorded_endpoints',
                'station_count': len(stations), 'emu_count': len(units), 'observed_emu_models': sorted(models),
                'unlocked_models': None, 'model_catalog_complete': False}

    def export(self, format_name='json', collection='entries'):
        if format_name == 'json':
            return json.dumps({'schema_version': 1, 'entries': self.all_records(), 'favorites': self.all_records('favorites')}, ensure_ascii=False, indent=2)
        if format_name != 'csv':
            raise ValueError('导出格式须为 json 或 csv')
        fields = ['id', *sorted(FAVORITE_FIELDS if collection == 'favorites' else ENTRY_FIELDS), 'revision', 'created_at', 'updated_at']
        output = io.StringIO(newline='')
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for row in self.all_records(collection):
            writer.writerow({k: "'" + v if isinstance(v, str) and v.startswith(('=', '+', '-', '@', '\t', '\r')) else v for k, v in row.items()})
        return output.getvalue()
