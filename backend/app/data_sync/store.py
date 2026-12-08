"""SQLite queue with cross-process leases and bounded public operational history."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import time
import uuid

DATASETS = ('gtfs', 'pack', 'stations', 'rail_code')
ACTIVE = ('queued', 'checking', 'downloading', 'validating', 'installing', 'retry_wait')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS dataset_state (
 dataset TEXT PRIMARY KEY, last_checked_at REAL, last_success_at REAL,
 next_check_at REAL NOT NULL DEFAULT 0, installed_version TEXT,
 available_version TEXT, failure_count INTEGER NOT NULL DEFAULT 0, last_error_code TEXT
);
CREATE TABLE IF NOT EXISTS update_job (
 id TEXT PRIMARY KEY, dataset TEXT NOT NULL, mode TEXT NOT NULL,
 state TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
 next_run_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 owner TEXT, lease_until REAL, payload TEXT NOT NULL DEFAULT '{}',
 result TEXT, error_code TEXT
);
CREATE INDEX IF NOT EXISTS ix_update_job_due ON update_job(state,next_run_at);
'''


class LeaseLost(RuntimeError):
    pass


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute('BEGIN IMMEDIATE')
            yield conn

    @staticmethod
    def decode(row):
        value = dict(row)
        for key in ('payload', 'result'):
            if key in value:
                value[key] = json.loads(value[key]) if value[key] else None
        return value

    def enqueue(self, dataset, mode='apply', *, due_only=False, now=None, expected_version=None):
        if dataset not in DATASETS or mode not in ('check', 'apply'):
            raise ValueError('未知数据集或更新模式')
        now = time.time() if now is None else now
        with self.transaction() as conn:
            conn.execute('INSERT OR IGNORE INTO dataset_state(dataset) VALUES(?)', (dataset,))
            existing = conn.execute("SELECT * FROM update_job WHERE dataset=? AND mode=? AND state NOT IN ('succeeded','failed') ORDER BY created_at LIMIT 1", (dataset,mode)).fetchone()
            if existing:
                # An apply must follow a running check, rather than silently become a check.
                if mode == 'check' or existing['mode'] == 'apply':
                    if expected_version:
                        payload=json.loads(existing['payload'])
                        pinned=payload.get('expected_version') or (payload.get('info') or {}).get('latest_version')
                        if pinned and pinned!=expected_version:
                            from app.updates.github import UpdateError
                            raise UpdateError('release_changed','已有更新任务的版本不同，请查看数据任务状态')
                        if existing['owner'] is None:
                            payload['expected_version']=expected_version
                            conn.execute('UPDATE update_job SET payload=? WHERE id=?',(json.dumps(payload),existing['id']))
                            existing=conn.execute('SELECT * FROM update_job WHERE id=?',(existing['id'],)).fetchone()
                    return self.decode(existing)
            if due_only and conn.execute('SELECT next_check_at FROM dataset_state WHERE dataset=?', (dataset,)).fetchone()[0] > now:
                return None
            if due_only and existing:
                return None
            job_id = uuid.uuid4().hex
            conn.execute('INSERT INTO update_job(id,dataset,mode,state,created_at,updated_at,next_run_at,payload) VALUES(?,?,?,?,?,?,?,?)',
                         (job_id, dataset, mode, 'queued', now, now, now,json.dumps({'expected_version':expected_version} if expected_version else {})))
            return self.decode(conn.execute('SELECT * FROM update_job WHERE id=?', (job_id,)).fetchone())

    def claim(self, owner, *, now=None, lease_s=60, job_ids=None):
        now = time.time() if now is None else now
        with self.transaction() as conn:
            # One job at a time across loops, workers and CLI processes.
            if conn.execute('SELECT 1 FROM update_job WHERE owner IS NOT NULL AND lease_until>? LIMIT 1', (now,)).fetchone():
                return None
            clause='';params=[now,now]
            if job_ids is not None:
                if not job_ids:
                    return None
                clause=' AND id IN ('+','.join('?' for _ in job_ids)+')'
                params.extend(job_ids)
            row = conn.execute("SELECT * FROM update_job WHERE state NOT IN ('succeeded','failed') AND next_run_at<=? AND (owner IS NULL OR lease_until<=?)"+clause+" ORDER BY created_at,id LIMIT 1",params).fetchone()
            if not row:
                return None
            conn.execute("UPDATE update_job SET owner=?,lease_until=?,attempts=attempts+1,updated_at=? WHERE id=?", (owner, now+lease_s, now, row['id']))
            return self.decode(conn.execute('SELECT * FROM update_job WHERE id=?', (row['id'],)).fetchone())

    def update(self, job_id, owner, *, phase=None, payload=None, now=None):
        now = time.time() if now is None else now
        with self.transaction() as conn:
            row = conn.execute('SELECT * FROM update_job WHERE id=? AND owner=? AND lease_until>?', (job_id, owner, now)).fetchone()
            if not row:
                raise LeaseLost('更新任务租约已失效')
            conn.execute('UPDATE update_job SET state=?,payload=?,lease_until=?,updated_at=? WHERE id=?',
                         (phase or row['state'], json.dumps(payload if payload is not None else json.loads(row['payload'])), now+60, now, job_id))

    def finish(self, job_id, owner, result, *, interval_s=86400, now=None):
        now = time.time() if now is None else now
        with self.transaction() as conn:
            row = conn.execute('SELECT * FROM update_job WHERE id=? AND owner=? AND lease_until>?', (job_id, owner, now)).fetchone()
            if not row:
                raise LeaseLost()
            conn.execute("UPDATE update_job SET state='succeeded',result=?,payload='{}',error_code=NULL,owner=NULL,lease_until=NULL,updated_at=? WHERE id=?", (json.dumps(result), now, job_id))
            conn.execute('UPDATE dataset_state SET last_checked_at=?,last_success_at=?,next_check_at=?,installed_version=COALESCE(?,installed_version),available_version=?,failure_count=0,last_error_code=NULL WHERE dataset=?',
                         (now, now, now+interval_s, result.get('installed_version'), result.get('available_version'), row['dataset']))
            # Keep all active jobs and the latest 100 completed jobs.
            conn.execute("DELETE FROM update_job WHERE state IN ('succeeded','failed') AND id NOT IN (SELECT id FROM update_job ORDER BY updated_at DESC LIMIT 100)")

    def fail(self, job_id, owner, code, *, retry_s=None, now=None):
        now = time.time() if now is None else now
        with self.transaction() as conn:
            row = conn.execute('SELECT * FROM update_job WHERE id=? AND owner=? AND lease_until>?', (job_id, owner, now)).fetchone()
            if not row:
                raise LeaseLost()
            state = 'retry_wait' if retry_s is not None else 'failed'
            due = now + (retry_s if retry_s is not None else 86400)
            conn.execute('UPDATE update_job SET state=?,error_code=?,next_run_at=?,owner=NULL,lease_until=NULL,updated_at=? WHERE id=?', (state, code, due, now, job_id))
            if state=='failed':
                conn.execute("UPDATE update_job SET payload='{}' WHERE id=?",(job_id,))
            conn.execute('UPDATE dataset_state SET last_checked_at=?,next_check_at=?,failure_count=failure_count+1,last_error_code=? WHERE dataset=?', (now,due, code, row['dataset']))

    def release(self, job_id, owner):
        with self.transaction() as conn:
            conn.execute('UPDATE update_job SET owner=NULL,lease_until=NULL WHERE id=? AND owner=?', (job_id, owner))

    def job(self, job_id):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute('SELECT * FROM update_job WHERE id=?', (job_id,)).fetchone()
            return self.decode(row) if row else None

    def status(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.row_factory = sqlite3.Row
            return {
                'datasets': [dict(r) for r in conn.execute('SELECT * FROM dataset_state ORDER BY dataset')],
                'jobs': [self.decode(r) for r in conn.execute('SELECT * FROM update_job ORDER BY updated_at DESC LIMIT 100')],
            }
