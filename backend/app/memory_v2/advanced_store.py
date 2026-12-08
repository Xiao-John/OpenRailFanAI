"""Durable incremental extraction, evidence and reversible automatic changes."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
from uuid import uuid4


def install(db):
    for sql in (
        'CREATE TABLE memory_jobs (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, source_id TEXT NOT NULL, source_hash TEXT NOT NULL, source_text TEXT NOT NULL, generation INTEGER NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, lease TEXT, due_at TEXT NOT NULL, created_at TEXT NOT NULL, result TEXT, extractor_version INTEGER NOT NULL DEFAULT 1, UNIQUE(session_id,source_id,source_hash,extractor_version))',
        'CREATE INDEX memory_job_due ON memory_jobs(state,due_at)',
        'CREATE TABLE memory_evidence (record_id TEXT NOT NULL, record_revision INTEGER NOT NULL, job_id TEXT NOT NULL, session_id TEXT NOT NULL, source_id TEXT NOT NULL, quote TEXT NOT NULL, observed_at TEXT NOT NULL, PRIMARY KEY(record_id,job_id))',
        'CREATE TABLE memory_changes (id TEXT PRIMARY KEY, record_id TEXT NOT NULL, record_revision INTEGER NOT NULL, previous_payload TEXT, previous_created_at TEXT, job_id TEXT NOT NULL, created_at TEXT NOT NULL)',
        'CREATE INDEX memory_change_record ON memory_changes(record_id,record_revision)',
        'CREATE TABLE memory_suppressed (identity TEXT PRIMARY KEY)',
    ):
        db.execute(sql)


def digest(value):
    return sha256(value.encode('utf-8')).hexdigest()


def identity(fields):
    return digest(json.dumps([fields['scope'], fields.get('session_id'), fields.get('semantic_key')], ensure_ascii=False)) if fields.get('semantic_key') else None


def eligible(text):
    return (isinstance(text, str) and len(text) <= 16000 and bool(re.search(r'我|本人', text))
            and not re.search(r'不要(?:再)?记|别记|不(?:要|用)记忆|不用记住|密码|身份证|护照号|验证码|密钥|api[_ -]?key|sk-[a-z0-9]{8,}', text, re.I))


def candidate(value, source):
    from .store import validate, timestamp, now
    if not isinstance(value, dict) or set(value) - {'kind', 'text', 'evidence', 'semantic_key', 'condition', 'tags', 'scope', 'valid_from', 'expires_at', 'replace'}:
        raise ValueError('自动记忆候选字段无效')
    quote = value.get('evidence')
    if (not isinstance(quote, str) or not 2 <= len(quote) <= 1200 or quote not in source
            or not re.search(r'我|本人', quote)
            or re.search(r'如果|假如|假设|比如|例如|朋友说|他说|她说|他人|别人|[“”「」"]', quote)):
        raise ValueError('自动记忆缺少明确的本人原文依据')
    kind = value.get('kind')
    if kind not in ('preference', 'profile', 'plan'):
        raise ValueError('自动记忆仅支持偏好、资料和有期限计划')
    if kind == 'preference' and not re.search(r'喜欢|偏好|习惯|通常|一般|优先|倾向|不爱|不喜欢|讨厌|改为|改成', quote):
        raise ValueError('偏好需要明确表达')
    if kind == 'profile' and not re.search(r'住在|居住|家在|来自|常驻|叫|名字|职业|工作|学生|是.*(?:爱好者|摄影师|铁路迷)', quote):
        raise ValueError('资料需要明确表达')
    if kind != 'plan' and re.search(r'这次|本次|今天|明天|暂时|偶尔|可能|也许|想试试', quote):
        raise ValueError('临时或不确定表达不进入长期记忆')
    key = value.get('semantic_key')
    if not isinstance(key, str) or not re.fullmatch(r'[a-z][a-z0-9_.-]{1,69}', key):
        raise ValueError('自动记忆需要稳定的语义槽位')
    condition = value.get('condition', '')
    if not isinstance(condition, str) or len(condition) > 100:
        raise ValueError('适用条件过长')
    if condition:
        key += '.' + digest(condition)[:16]
    fields = validate({k: v for k, v in value.items() if k in {'kind', 'text', 'tags', 'scope', 'valid_from', 'expires_at'}} | {
        'source': 'auto_memory', 'semantic_key': key,
    }, partial=True)
    if fields.get('scope', 'global') == 'session':
        fields['session_id'] = None  # Bound to the trusted job session on commit.
    if condition:
        fields['tags'] = list(dict.fromkeys([*fields.get('tags', []), condition]))[:16]
    if kind == 'plan':
        expiry = timestamp(fields.get('expires_at'))
        if not expiry or expiry <= now():
            raise ValueError('计划需要未来的明确截止时间')
    replace = value.get('replace', False)
    if type(replace) is not bool:
        raise ValueError('替代标记须为布尔值')
    replace = replace and bool(re.search(r'以后|改为|改成|不再|现在|更正|纠正|搬到|已经搬', quote))
    return fields, quote, replace


class AdvancedStore:
    @staticmethod
    def _cancel_jobs(db):
        db.execute('UPDATE settings SET generation=generation+1 WHERE id=1')
        db.execute("UPDATE memory_jobs SET state='cancelled',source_text='',lease=NULL WHERE state IN ('pending','running','retry')")

    @staticmethod
    def _erase_derived(db, record_id):
        db.execute("UPDATE memory_jobs SET result=NULL WHERE result LIKE ?", ('%' + record_id + '%',))
        db.execute('DELETE FROM memory_evidence WHERE record_id=?', (record_id,))
        db.execute('DELETE FROM memory_changes WHERE record_id=?', (record_id,))

    def enqueue_auto(self, session_id, source_id, text):
        from .store import session, now
        session(session_id)
        session(source_id)
        if not isinstance(text, str) or len(text) > 16000:
            return None
        accepted = eligible(text)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            state = self._settings(db)
            if not state['enabled'] or not state['advanced_enabled']:
                return None
            hashed = digest(text)
            old = db.execute('SELECT id FROM memory_jobs WHERE session_id=? AND source_id=? AND source_hash=?', (session_id, source_id, hashed)).fetchone()
            latest = db.execute('SELECT source_hash FROM memory_jobs WHERE session_id=? AND source_id=? ORDER BY created_at DESC,id DESC LIMIT 1', (session_id, source_id)).fetchone()
            if not accepted and latest is None:
                return None
            if old and latest and latest['source_hash'] == hashed:
                return old['id']
            # An edited message replaces its old source version. Retract only
            # untouched automatic records derived from that exact source.
            stale = db.execute('SELECT e.record_id,e.record_revision FROM memory_evidence e JOIN memory_jobs j ON e.job_id=j.id WHERE j.session_id=? AND j.source_id=?', (session_id, source_id)).fetchall()
            changed = False
            for evidence in stale:
                row = db.execute('SELECT * FROM records WHERE id=?', (evidence['record_id'],)).fetchone()
                db.execute('DELETE FROM memory_evidence WHERE record_id=? AND job_id IN (SELECT id FROM memory_jobs WHERE session_id=? AND source_id=?)', (evidence['record_id'], session_id, source_id))
                changed = True
                if row and row['revision'] == evidence['record_revision'] and json.loads(row['payload'])['source'] == 'auto_memory':
                    if db.execute('SELECT 1 FROM memory_evidence WHERE record_id=? AND record_revision=?', (row['id'], row['revision'])).fetchone():
                        continue
                    previous = db.execute('SELECT * FROM memory_changes WHERE record_id=? AND record_revision=?', (row['id'], row['revision'])).fetchone()
                    if previous and previous['previous_payload']:
                        self._write(db, row['id'], json.loads(previous['previous_payload']), row['revision'] + 1, previous['previous_created_at'])
                        db.execute('DELETE FROM memory_changes WHERE id=?', (previous['id'],))
                        continue
                    db.execute('DELETE FROM records WHERE id=?', (row['id'],))
                    db.execute('DELETE FROM terms WHERE record_id=?', (row['id'],))
                    self._erase_derived(db, row['id'])
                    changed = True
            if changed:
                self._bump(db)
            db.execute("UPDATE memory_jobs SET state='cancelled',source_text='',lease=NULL WHERE session_id=? AND source_id=? AND state IN ('pending','running','retry')", (session_id, source_id))
            job = old['id'] if old else uuid4().hex
            instant = now()
            generation = db.execute('SELECT generation FROM settings WHERE id=1').fetchone()[0]
            if old:
                db.execute("UPDATE memory_jobs SET source_text=?,generation=?,state=?,attempts=0,lease=NULL,due_at=?,created_at=?,result=NULL WHERE id=?", (text if accepted else '', generation, 'pending' if accepted else 'cancelled', instant, instant, job))
            else:
                db.execute('INSERT INTO memory_jobs(id,session_id,source_id,source_hash,source_text,generation,state,due_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                           (job, session_id, source_id, hashed, text if accepted else '', generation, 'pending' if accepted else 'cancelled', instant, instant))
            return job

    def claim_auto(self):
        from .store import now
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            state = self._settings(db)
            if not state['enabled'] or not state['advanced_enabled']:
                return None
            instant = now()
            db.execute("UPDATE memory_jobs SET state='failed',source_text='',lease=NULL WHERE state='running' AND due_at<=? AND attempts>=3", (instant,))
            generation = db.execute('SELECT generation FROM settings WHERE id=1').fetchone()[0]
            row = db.execute("SELECT * FROM memory_jobs WHERE generation=? AND state IN ('pending','retry','running') AND due_at<=? AND attempts<3 ORDER BY created_at,id LIMIT 1", (generation, instant)).fetchone()
            if not row:
                return None
            lease = uuid4().hex
            due = (datetime.now(timezone.utc) + timedelta(seconds=90)).isoformat(timespec='microseconds')
            db.execute("UPDATE memory_jobs SET state='running',lease=?,due_at=?,attempts=attempts+1 WHERE id=?", (lease, due, row['id']))
            return {**dict(row), 'lease': lease, 'attempts': row['attempts'] + 1}

    def fail_auto(self, job_id, lease):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT attempts FROM memory_jobs WHERE id=? AND lease=? AND state='running'", (job_id, lease)).fetchone()
            if not row:
                return
            failed = row['attempts'] >= 3
            due = (datetime.now(timezone.utc) + timedelta(seconds=30 * row['attempts'])).isoformat(timespec='microseconds')
            db.execute("UPDATE memory_jobs SET state=?,lease=NULL,due_at=?,source_text=CASE WHEN ? THEN '' ELSE source_text END WHERE id=?", ('failed' if failed else 'retry', due, failed, job_id))

    def apply_auto(self, job_id, lease, values):
        from .store import validate, now, Conflict, FIELDS
        if not isinstance(values, list) or len(values) > 4:
            raise ValueError('每次最多提取四条记忆')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            job = db.execute("SELECT * FROM memory_jobs WHERE id=? AND lease=? AND state='running'", (job_id, lease)).fetchone()
            if not job:
                raise Conflict('记忆任务已结束或失效')
            state = self._settings(db)
            generation = db.execute('SELECT generation FROM settings WHERE id=1').fetchone()[0]
            if not state['enabled'] or not state['advanced_enabled'] or generation != job['generation']:
                raise Conflict('自动记忆已关闭或任务已过期')
            result = {'saved': [], 'drafts': [], 'skipped': 0}
            seen = set()
            for value in values:
                try:
                    fields, quote, replace = candidate(value, job['source_text'])
                    if fields.get('scope') == 'session':
                        fields['session_id'] = job['session_id']
                    fields = validate(fields)
                except ValueError:
                    result['skipped'] += 1
                    continue
                key = identity(fields)
                if key in seen or db.execute('SELECT 1 FROM memory_suppressed WHERE identity=?', (key,)).fetchone():
                    result['skipped'] += 1
                    continue
                seen.add(key)
                semantic = json.dumps([fields['scope'], fields['session_id'], fields['semantic_key']], ensure_ascii=False)
                row = db.execute('SELECT * FROM records WHERE semantic_identity=?', (semantic,)).fetchone()
                previous = json.loads(row['payload']) if row else None
                if row and previous['archived']:
                    result['skipped'] += 1
                    continue
                if row and previous.get('expires_at') and previous['expires_at'] <= now():
                    replace = True
                if row and previous['text'] != fields['text'] and not replace:
                    draft_id = uuid4().hex
                    db.execute('INSERT INTO drafts VALUES(?,?,?,?,?,?,NULL)', (draft_id, job['session_id'], 'update', row['id'], json.dumps(fields, ensure_ascii=False), row['revision']))
                    result['drafts'].append({'draft_id': draft_id, 'session_id': job['session_id'], 'operation': 'update', 'record_id': row['id'], 'expected_revision': row['revision'], 'fields': fields, 'status': 'pending_confirmation', 'editable_fields': sorted(FIELDS)})
                    continue
                target = row['id'] if row else uuid4().hex
                if row and previous['text'] == fields['text']:
                    revision = row['revision']
                    self._bump(db)
                else:
                    revision = row['revision'] + 1 if row else 1
                    db.execute('INSERT INTO memory_changes VALUES(?,?,?,?,?,?,?)', (uuid4().hex, target, revision, row['payload'] if row else None, row['created_at'] if row else None, job_id, now()))
                    self._write(db, target, fields, revision, row['created_at'] if row else now())
                    self._bump(db)
                db.execute('INSERT OR REPLACE INTO memory_evidence VALUES(?,?,?,?,?,?,?)', (target, revision, job_id, job['session_id'], job['source_id'], quote, job['created_at']))
                result['saved'].append({'id': target, 'revision': revision})
            db.execute("UPDATE memory_jobs SET state='done',source_text='',lease=NULL,result=? WHERE id=?", (json.dumps(result, ensure_ascii=False), job_id))
            return result

    def auto_status(self):
        with self.connection() as db:
            db.execute('BEGIN')
            counts = {r['state']: r['n'] for r in db.execute('SELECT state,count(*) AS n FROM memory_jobs GROUP BY state')}
            drafts = []
            for row in db.execute("SELECT result FROM memory_jobs WHERE result IS NOT NULL ORDER BY created_at DESC LIMIT 30"):
                for draft in json.loads(row['result']).get('drafts', []):
                    pending = db.execute('SELECT result FROM drafts WHERE id=?', (draft['draft_id'],)).fetchone()
                    if pending and pending['result'] is None:
                        drafts.append(draft)
            return {'counts': counts, 'drafts': drafts[:12]}

    def undo_auto(self, record_id, expected_revision, session_id=None):
        from .store import Conflict, validate, now
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM records WHERE id=?', (record_id,)).fetchone()
            if not row or not self._visible(self._record(row), session_id):
                raise KeyError('记忆不存在或不属于当前会话')
            if type(expected_revision) is not int or row['revision'] != expected_revision:
                raise Conflict('记忆版本已变化，请刷新后撤销')
            change = db.execute('SELECT * FROM memory_changes WHERE record_id=? AND record_revision=?', (record_id, expected_revision)).fetchone()
            if not change:
                raise Conflict('当前版本没有可撤销的自动记忆变更')
            fields = json.loads(row['payload'])
            key = identity(fields)
            if key:
                db.execute('INSERT OR IGNORE INTO memory_suppressed VALUES(?)', (key,))
            if change['previous_payload'] is None:
                db.execute('DELETE FROM records WHERE id=?', (record_id,))
                db.execute('DELETE FROM terms WHERE record_id=?', (record_id,))
                self._erase_derived(db, record_id)
                result = {'status': 'deleted', 'id': record_id}
            else:
                previous = validate(json.loads(change['previous_payload']))
                self._write(db, record_id, previous, expected_revision + 1, change['previous_created_at'] or now())
                db.execute('DELETE FROM memory_evidence WHERE record_id=? AND record_revision=?', (record_id, expected_revision))
                db.execute('DELETE FROM memory_changes WHERE id=?', (change['id'],))
                result = {'status': 'saved', 'record': self._record(db.execute('SELECT * FROM records WHERE id=?', (record_id,)).fetchone(), db)}
            # Completed draft results may contain an earlier version's body.
            db.execute('DELETE FROM drafts WHERE target_id=?', (record_id,))
            result['store_revision'] = self._bump(db)
            return result
