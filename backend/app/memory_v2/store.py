"""Device-local, opt-in structured memory with explicit transactional confirmation."""
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
import json
import re
import sqlite3
from uuid import uuid4
from .advanced_store import AdvancedStore, identity as automatic_identity, install as install_advanced

KINDS = ('preference', 'profile', 'plan', 'note')
FIELDS = {'kind', 'text', 'tags', 'source', 'scope', 'session_id', 'valid_from', 'expires_at', 'semantic_key', 'archived'}


class Conflict(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def session(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128 or any(ord(c) < 32 for c in value):
        raise ValueError('需要有效会话标识')
    return value


def timestamp(value):
    if value is None or value == '':
        return None
    if not isinstance(value, str):
        raise ValueError('日期必须为 ISO 日期或带时区时间')
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            parsed = datetime.combine(date.fromisoformat(value), datetime.min.time(), timezone.utc)
        else:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                raise ValueError('时间必须包含时区')
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds')
    except (ValueError, OverflowError):
        raise ValueError('日期或时间格式无效') from None


def validate(fields, partial=False):
    if not isinstance(fields, dict) or set(fields) - FIELDS:
        raise ValueError('记忆字段不受支持')
    result = dict(fields) if partial else dict(kind='note', tags=[], source='user', scope='global', session_id=None,
                                             valid_from=None, expires_at=None, semantic_key=None, archived=False)
    result.update(fields)
    if not partial and 'text' not in result:
        raise ValueError('记忆正文不能为空')
    for key in ('text', 'source', 'semantic_key'):
        if key not in result:
            continue
        value = result[key]
        if key == 'semantic_key' and value is None:
            continue
        if not isinstance(value, str) or not value.strip() or len(value) > (2100 if key == 'text' else 100) or '\x00' in value:
            raise ValueError('记忆文本字段无效')
        result[key] = value.strip()
    if 'kind' in result and result['kind'] not in KINDS:
        raise ValueError('记忆类型无效')
    if 'scope' in result and result['scope'] not in ('global', 'session'):
        raise ValueError('记忆范围无效')
    if 'archived' in result and type(result['archived']) is not bool:
        raise ValueError('停用状态须为布尔值')
    if 'tags' in result:
        tags = result['tags']
        if not isinstance(tags, list) or len(tags) > 16 or any(not isinstance(t, str) or not t.strip() or len(t) > 40 or '\x00' in t for t in tags):
            raise ValueError('标签最多16个，每项1至40字符')
        result['tags'] = list(dict.fromkeys(t.strip() for t in tags))
    for key in ('valid_from', 'expires_at'):
        if key in result:
            result[key] = timestamp(result[key])
    if not partial:
        if result['scope'] == 'session':
            session(result['session_id'])
        else:
            result['session_id'] = None
        if result['valid_from'] and result['expires_at'] and result['valid_from'] >= result['expires_at']:
            raise ValueError('失效时间必须晚于生效时间')
        if result['kind'] == 'plan' and not result['expires_at']:
            raise ValueError('短期计划需要明确的失效时间')
    return result


def terms(text):
    values = set(re.findall(r'[a-z0-9]+', text.lower()))
    for run in re.findall(r'[\u3400-\u9fff]+', text):
        values.update(run[i:i+2] for i in range(len(run)-1))
        if len(run) == 1:
            values.add(run)
    return values


def get_store():
    from app.config import get_settings
    from app.data.dict import db_path
    configured = getattr(get_settings(), 'memory_db_path', '')
    return Store(Path(configured) if configured else db_path().parent / 'memory_v2.db')


class Store(AdvancedStore):
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version == 5:
                return
            if version not in (0, 1, 2, 3, 4):
                raise ValueError('记忆数据库版本不受支持')
            # Recheck after taking the writer lock: requests can open the same
            # older database concurrently during its first use after an upgrade.
            db.execute('BEGIN IMMEDIATE')
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version == 5:
                return
            if version == 0:
                for statement in (
                    'CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL, revision INTEGER NOT NULL, advanced_enabled INTEGER NOT NULL DEFAULT 0)',
                    'INSERT INTO settings(id,enabled,revision) VALUES(1,0,0)',
                    'CREATE TABLE records (id TEXT PRIMARY KEY, payload TEXT NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, semantic_identity TEXT UNIQUE)',
                    'CREATE TABLE terms (term TEXT NOT NULL, record_id TEXT NOT NULL, PRIMARY KEY(term,record_id))',
                    'CREATE INDEX term_record ON terms(record_id)',
                    'CREATE TABLE drafts (id TEXT PRIMARY KEY, session TEXT NOT NULL, operation TEXT NOT NULL, target_id TEXT, fields TEXT NOT NULL, expected_revision INTEGER, result TEXT)',
                    'CREATE INDEX draft_target ON drafts(target_id)',
                ):
                    db.execute(statement)
            elif version == 1:
                db.execute('ALTER TABLE settings ADD COLUMN advanced_enabled INTEGER NOT NULL DEFAULT 0')
            elif version not in (2, 3, 4):
                raise ValueError('记忆数据库版本不受支持')
            if version < 3:
                db.execute('ALTER TABLE settings ADD COLUMN cross_session_enabled INTEGER NOT NULL DEFAULT 0')
                db.execute('ALTER TABLE settings ADD COLUMN generation INTEGER NOT NULL DEFAULT 0')
                install_advanced(db)
            if version < 4:
                db.execute('CREATE TABLE memory_source_epochs (session_id TEXT NOT NULL, source_id TEXT NOT NULL, epoch INTEGER NOT NULL, PRIMARY KEY(session_id,source_id))')
            db.execute('CREATE TABLE memory_session_epochs (session_id TEXT PRIMARY KEY, epoch INTEGER NOT NULL)')
            db.execute('''CREATE TABLE memory_retractions (
                session_id TEXT NOT NULL, operation_id TEXT NOT NULL,
                request_hash TEXT NOT NULL, result TEXT NOT NULL,
                PRIMARY KEY(session_id,operation_id))''')
            db.execute('CREATE INDEX memory_evidence_source ON memory_evidence(session_id,source_id)')
            db.execute('PRAGMA user_version=5')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA secure_delete=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _settings(db):
        row = db.execute('SELECT enabled,advanced_enabled,cross_session_enabled,revision FROM settings WHERE id=1').fetchone()
        return {'enabled': bool(row['enabled']), 'advanced_enabled': bool(row['advanced_enabled']),
                'cross_session_enabled': bool(row['cross_session_enabled']), 'revision': row['revision'], 'schema_version': 3}

    @staticmethod
    def _bump(db):
        db.execute('UPDATE settings SET revision=revision+1 WHERE id=1')
        return db.execute('SELECT revision FROM settings WHERE id=1').fetchone()[0]

    def settings(self):
        with self.connection() as db:
            return self._settings(db)

    def context_settings(self):
        """Request-only invalidation state; public settings keep their contract."""
        with self.connection() as db:
            db.execute('BEGIN')
            return {**self._settings(db), '_generation': db.execute('SELECT generation FROM settings WHERE id=1').fetchone()[0]}

    @staticmethod
    def _source_guard(db, session_id, source_id):
        row = db.execute('''SELECT generation,
            (SELECT epoch FROM memory_source_epochs WHERE session_id=? AND source_id=?) AS source_epoch,
            (SELECT epoch FROM memory_session_epochs WHERE session_id=?) AS session_epoch
            FROM settings WHERE id=1''', (session_id, source_id, session_id)).fetchone()
        guard = {'generation': row['generation'], 'epoch': row['source_epoch'] or 0}
        if row['session_epoch']:
            guard['session_epoch'] = row['session_epoch']
        return guard

    def source_guard(self, session_id, source_id):
        session(session_id)
        session(source_id)
        with self.connection() as db:
            db.execute('BEGIN')
            return self._source_guard(db, session_id, source_id)

    def context_current(self, snapshot, records, session_id=None):
        """Check access revocation and only the records actually disclosed."""
        with self.connection() as db:
            db.execute('BEGIN')
            settings = self._settings(db)
            generation = db.execute('SELECT generation FROM settings WHERE id=1').fetchone()[0]
            if settings['enabled'] != snapshot['enabled'] or generation != snapshot['_generation']:
                return False
            source = snapshot.get('_source')
            if source and self._source_guard(db, source['session_id'], source['source_id']) != source['guard']:
                return False
            if snapshot.get('cross_session_enabled') and not settings['cross_session_enabled']:
                return False
            instant = now()
            for record in records:
                row = db.execute('SELECT * FROM records WHERE id=?', (record['id'],)).fetchone()
                if row is None or row['revision'] != record['revision']:
                    return False
                current = self._record(row)
                if (not self._visible(current, session_id) or current['archived']
                        or (current['valid_from'] and current['valid_from'] > instant)
                        or (current['expires_at'] and current['expires_at'] <= instant)):
                    return False
            return True

    def set_enabled(self, enabled):
        return self.set_settings(enabled=enabled)

    def set_settings(self, **changes):
        if not changes or set(changes) - {'enabled', 'advanced_enabled', 'cross_session_enabled'}:
            raise ValueError('需要指定受支持的记忆开关')
        if any(type(value) is not bool for value in changes.values()):
            raise ValueError('开关须为布尔值')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            current = self._settings(db)
            if any(current[key] != value for key, value in changes.items()):
                for key, value in changes.items():
                    db.execute(f'UPDATE settings SET {key}=? WHERE id=1', (int(value),))
                if changes.get('enabled') is False or changes.get('advanced_enabled') is False:
                    self._cancel_jobs(db)
                self._bump(db)
            return self._settings(db)

    @staticmethod
    def _record(row, db=None, *, evidence_limit=4, quote_limit=None):
        result = {**json.loads(row['payload']), 'id': row['id'], 'revision': row['revision'],
                  'created_at': row['created_at'], 'updated_at': row['updated_at']}
        if db is not None:
            evidence = [dict(r) for r in db.execute('SELECT session_id,source_id,quote,observed_at FROM memory_evidence WHERE record_id=? ORDER BY observed_at DESC LIMIT ?', (row['id'], evidence_limit))]
            if quote_limit is not None:
                for item in evidence:
                    item['quote_truncated'] = len(item['quote']) > quote_limit
                    item['quote'] = item['quote'][:quote_limit]
            if evidence:
                result['evidence'] = evidence
            result['undo_available'] = bool(db.execute('SELECT 1 FROM memory_changes WHERE record_id=? AND record_revision=?', (row['id'], row['revision'])).fetchone())
        return result

    @staticmethod
    def _visible(record, session_id):
        return record['scope'] == 'global' or record['session_id'] == session_id

    def get(self, record_id, session_id=None):
        with self.connection() as db:
            row = db.execute('SELECT * FROM records WHERE id=?', (record_id,)).fetchone()
            if not row or not self._visible(self._record(row), session_id):
                raise KeyError('记忆不存在或不属于当前会话')
            return self._record(row, db)

    def list_records(self, session_id=None, include_archived=False):
        with self.connection() as db:
            db.execute('BEGIN')
            records = [self._record(row, db) for row in db.execute('SELECT * FROM records ORDER BY updated_at DESC,id')]
            revision = self._settings(db)['revision']
        return {'records': [r for r in records if self._visible(r, session_id) and (include_archived or not r['archived'])], 'revision': revision}

    def retrieve(self, query, session_id=None, limit=8, char_budget=4000, exclude_ids=None, *, context_snapshot=False):
        if exclude_ids is not None and (not isinstance(exclude_ids, list) or len(exclude_ids) > 256 or any(not isinstance(v, str) for v in exclude_ids)):
            raise ValueError('排除记录列表无效')
        excluded = set(exclude_ids or [])
        if not isinstance(query, str) or len(query) > 4000 or type(limit) is not int or not 1 <= limit <= 8 or type(char_budget) is not int or not 1 <= char_budget <= 4000:
            raise ValueError('检索参数无效')
        requested = sorted(terms(query))[:256]
        with self.connection() as db:
            db.execute('BEGIN')
            settings = self._settings(db)
            result = {**settings, 'records': [], 'refs': [], 'matched_reasons': [], 'truncated': False}
            if context_snapshot:
                result['_generation'] = db.execute('SELECT generation FROM settings WHERE id=1').fetchone()[0]
            if not settings['enabled'] or not requested:
                return result
            placeholders = ','.join('?' for _ in requested)
            rows = db.execute(f'SELECT r.* FROM records r WHERE r.id IN (SELECT record_id FROM terms WHERE term IN ({placeholders}))', requested)
            candidates = []
            instant = now()
            for row in rows:
                record = self._record(row, db, evidence_limit=1, quote_limit=240)
                if record['id'] in excluded or not self._visible(record, session_id) or record['archived'] or (record['valid_from'] and record['valid_from'] > instant) or (record['expires_at'] and record['expires_at'] <= instant):
                    continue
                matched = sorted(set(requested) & terms(record['text']+' '+' '.join(record['tags'])))
                if matched:
                    candidates.append((len(matched), record, matched))
            candidates.sort(key=lambda item: (-item[0], item[1]['id']))
            used = 6
            for _, record, matched in candidates:
                # Budget the full structured record, not just the prose field.
                reason = {'id': record['id'], 'matched_terms': matched}
                size = len(json.dumps(record, ensure_ascii=False)) + len(json.dumps(reason, ensure_ascii=False)) + len(json.dumps({'id': record['id'], 'revision': record['revision']})) + 6
                if len(result['records']) >= limit or used+size > char_budget:
                    result['truncated'] = True
                    continue
                used += size
                result['records'].append(record)
                result['refs'].append({'id': record['id'], 'revision': record['revision']})
                result['matched_reasons'].append(reason)
            return result

    def propose(self, session_id, operation='create', record_id=None, fields=None, expected_revision=None, *, require_enabled=False, store_revision=None):
        session(session_id)
        if operation not in ('create', 'update', 'delete', 'archive'):
            raise ValueError('记忆操作无效')
        fields = validate(fields or {}, partial=operation != 'create')
        if operation == 'create' and (record_id is not None or expected_revision is not None):
            raise ValueError('新增不能指定目标版本')
        if operation in ('delete', 'archive') and fields:
            raise ValueError('删除或停用不能带编辑字段')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            current = self._settings(db)
            if require_enabled and not current['enabled']:
                raise Conflict('个人记忆已关闭')
            if store_revision is not None and current['revision'] != store_revision:
                raise Conflict('个人记忆已变更，请重新生成草稿')
            if operation != 'create':
                row = db.execute('SELECT * FROM records WHERE id=?', (record_id,)).fetchone()
                if row is None or not self._visible(self._record(row), session_id):
                    raise KeyError('记忆不存在或不属于当前会话')
                if type(expected_revision) is not int or expected_revision != row['revision']:
                    raise Conflict('记忆版本已变化，请重新读取')
                if operation == 'update':
                    fields = validate({**json.loads(row['payload']), **fields})
                elif operation == 'archive':
                    fields = {**json.loads(row['payload']), 'archived': True}
            if fields.get('scope') == 'session' and fields.get('session_id') != session_id:
                raise ValueError('会话记忆须属于当前会话')
            identifier = uuid4().hex
            db.execute('INSERT INTO drafts VALUES(?,?,?,?,?,?,NULL)', (identifier, session_id, operation, record_id, json.dumps(fields, ensure_ascii=False), expected_revision))
        return {'draft_id': identifier, 'operation': operation, 'record_id': record_id, 'expected_revision': expected_revision,
                'fields': fields, 'status': 'pending_confirmation', 'editable_fields': sorted(FIELDS) if operation in ('create', 'update') else []}

    def _write(self, db, identifier, fields, revision, created_at):
        identity = json.dumps([fields['scope'], fields['session_id'], fields['semantic_key']], ensure_ascii=False) if fields['semantic_key'] else None
        other = db.execute('SELECT id FROM records WHERE semantic_identity=? AND id<>?', (identity, identifier)).fetchone() if identity else None
        if other:
            raise Conflict('相同语义键已有记忆，请明确编辑原记录')
        db.execute('INSERT OR REPLACE INTO records VALUES(?,?,?,?,?,?)', (identifier, json.dumps(fields, ensure_ascii=False), revision, created_at, now(), identity))
        db.execute('DELETE FROM terms WHERE record_id=?', (identifier,))
        db.executemany('INSERT INTO terms VALUES(?,?)', [(term, identifier) for term in terms(fields['text']+' '+' '.join(fields['tags']))])

    def confirm(self, session_id, draft_id, confirmed, edits=None):
        session(session_id)
        if confirmed is not True:
            raise ValueError('请明确确认记忆变更')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            draft = db.execute('SELECT * FROM drafts WHERE id=? AND session=?', (draft_id, session_id)).fetchone()
            if draft is None:
                raise KeyError('草稿不存在或不属于当前会话')
            if draft['result'] is not None:
                return json.loads(draft['result'])
            operation = draft['operation']
            if operation in ('delete', 'archive') and edits:
                raise ValueError('删除或停用确认不能编辑字段')
            target = draft['target_id'] or uuid4().hex
            row = db.execute('SELECT * FROM records WHERE id=?', (target,)).fetchone()
            if operation != 'create' and (row is None or row['revision'] != draft['expected_revision']):
                raise Conflict('记忆版本已变化，请重新创建草稿')
            if operation == 'delete':
                key = automatic_identity(json.loads(row['payload']))
                if key:
                    db.execute('INSERT OR IGNORE INTO memory_suppressed VALUES(?)', (key,))
                self._erase_derived(db, target)
                db.execute('DELETE FROM records WHERE id=?', (target,))
                db.execute('DELETE FROM terms WHERE record_id=?', (target,))
                db.execute('DELETE FROM drafts WHERE target_id=? AND id<>?', (target, draft_id))
                result = {'status': 'deleted', 'id': target}
            else:
                fields = validate({**json.loads(draft['fields']), **validate(edits or {}, partial=True)})
                if fields['source'] == 'auto_memory':
                    fields['source'] = 'user'
                if fields['scope'] == 'session' and fields['session_id'] != session_id:
                    raise ValueError('会话记忆须属于当前会话')
                key = automatic_identity(fields)
                if key:
                    if fields['archived']:
                        db.execute('INSERT OR IGNORE INTO memory_suppressed VALUES(?)', (key,))
                    else:
                        db.execute('DELETE FROM memory_suppressed WHERE identity=?', (key,))
                self._write(db, target, fields, 1 if row is None else row['revision']+1, now() if row is None else row['created_at'])
                result = {'status': 'saved', 'record': self._record(db.execute('SELECT * FROM records WHERE id=?', (target,)).fetchone(), db)}
            result['store_revision'] = self._bump(db)
            db.execute('UPDATE drafts SET target_id=?,fields=?,result=? WHERE id=?', (target, '{}', json.dumps(result, ensure_ascii=False), draft_id))
            return result

    def clear(self, confirmed):
        if confirmed is not True:
            raise ValueError('请明确确认清空')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            for table in ('terms', 'drafts', 'records'):
                db.execute(f'DELETE FROM {table}')
            self._cancel_jobs(db)
            for table in ('memory_evidence', 'memory_changes'):
                db.execute(f'DELETE FROM {table}')
            db.execute("UPDATE memory_jobs SET source_text='',result=NULL,state='cancelled',lease=NULL")
            return {'status': 'cleared', 'revision': self._bump(db)}

    def export(self):
        with self.connection() as db:
            db.execute('BEGIN')
            return {'schema_version': 3, 'settings': self._settings(db),
                    'records': [self._record(row, db) for row in db.execute('SELECT * FROM records ORDER BY created_at,id')]}

