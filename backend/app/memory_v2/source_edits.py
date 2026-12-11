"""Retract automatic evidence when the user edits or truncates saved messages."""
import json


def retract_sources(store, session_id, source_ids):
    from .store import session
    session(session_id)
    if not isinstance(source_ids, list) or len(source_ids) > 120:
        raise ValueError('一次最多撤回120条消息来源')
    identifiers = list(dict.fromkeys(session(value) for value in source_ids))
    with store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        return retract_in_transaction(store, db, session_id, identifiers)


def retract_in_transaction(store, db, session_id, identifiers):
    """Share one rollback policy with edited-message enqueue under the writer lock."""
    from .store import now
    if not identifiers:
        return {'status': 'unchanged', 'revision': store._settings(db)['revision']}
    # Fence requests which started before the edit, including requests still
    # awaiting the model that have not created any extraction job yet.
    db.executemany('INSERT INTO memory_source_epochs(session_id,source_id,epoch) VALUES(?,?,1) ON CONFLICT(session_id,source_id) DO UPDATE SET epoch=epoch+1',
                   [(session_id, identifier) for identifier in identifiers])
    marks = ','.join('?' for _ in identifiers)
    jobs = db.execute(f'SELECT id,result FROM memory_jobs WHERE session_id=? AND source_id IN ({marks})', (session_id, *identifiers)).fetchall()
    affected = set()
    for job in jobs:
        affected.update(r[0] for r in db.execute('SELECT record_id FROM memory_evidence WHERE job_id=?', (job['id'],)))
        for draft in json.loads(job['result'] or '{}').get('drafts', []):
            db.execute('DELETE FROM drafts WHERE id=? AND session=?', (draft['draft_id'], session_id))
        db.execute('DELETE FROM memory_evidence WHERE job_id=?', (job['id'],))
        db.execute("UPDATE memory_jobs SET state='cancelled',source_text='',result=NULL,lease=NULL WHERE id=?", (job['id'],))
    for identifier in affected:
        row = db.execute('SELECT * FROM records WHERE id=?', (identifier,)).fetchone()
        if row is None or json.loads(row['payload'])['source'] != 'auto_memory':
            continue  # Explicit user edits continue to belong to the user.
        if db.execute('SELECT 1 FROM memory_evidence WHERE record_id=? AND record_revision=?', (identifier, row['revision'])).fetchone():
            continue
        previous = None
        for change in db.execute('SELECT * FROM memory_changes WHERE record_id=? ORDER BY record_revision DESC', (identifier,)):
            if change['previous_payload'] is None:
                continue
            payload = json.loads(change['previous_payload'])
            previous_revision = change['record_revision'] - 1
            if payload['source'] != 'auto_memory' or db.execute('SELECT 1 FROM memory_evidence WHERE record_id=? AND record_revision=?', (identifier, previous_revision)).fetchone():
                previous = payload, previous_revision, change['previous_created_at']
                break
        if previous:
            payload, supported_revision, created_at = previous
            store._write(db, identifier, payload, row['revision'] + 1, created_at or now())
            db.execute('UPDATE memory_evidence SET record_revision=? WHERE record_id=? AND record_revision=?', (row['revision'] + 1, identifier, supported_revision))
            # Earlier snapshots still provide the next rollback target. A later
            # retraction must be able to reach a manual or supported predecessor.
        else:
            db.execute('DELETE FROM records WHERE id=?', (identifier,))
            db.execute('DELETE FROM terms WHERE record_id=?', (identifier,))
            store._erase_derived(db, identifier)
        db.execute('DELETE FROM drafts WHERE target_id=?', (identifier,))
    revision = store._bump(db) if affected else store._settings(db)['revision']
    return {'status': 'retracted', 'revision': revision, 'sources': len(jobs)}
