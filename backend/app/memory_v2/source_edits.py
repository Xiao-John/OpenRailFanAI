"""Retract automatic evidence when messages or a whole conversation are removed."""
import json


def retract_sources(store, session_id, source_ids=None, *, all_sources=False, operation_id=None):
    from .advanced_store import digest
    from .store import Conflict, session

    session(session_id)
    if type(all_sources) is not bool:
        raise ValueError('撤回范围须为布尔值')
    if all_sources and source_ids is None:
        source_ids = []
    if not isinstance(source_ids, list) or len(source_ids) > 120:
        raise ValueError('一次最多撤回120条消息来源')
    if all_sources and source_ids:
        raise ValueError('撤回整个会话时不能同时指定消息来源')
    identifiers = sorted({session(value) for value in source_ids})
    if operation_id is not None:
        session(operation_id)
        # The order of messages in an edit is immaterial. Keep only a digest
        # of the target set and a response without any conversation text.
        fingerprint = digest(json.dumps([all_sources, identifiers], separators=(',', ':')))
    with store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        if operation_id is not None:
            previous = db.execute('SELECT request_hash,result FROM memory_retractions WHERE session_id=? AND operation_id=?',
                                  (session_id, operation_id)).fetchone()
            if previous:
                if previous['request_hash'] != fingerprint:
                    raise Conflict('同一个撤回操作标识对应不同的消息来源')
                return json.loads(previous['result'])
        result = retract_in_transaction(store, db, session_id, identifiers, all_sources=all_sources)
        if operation_id is not None:
            db.execute('INSERT INTO memory_retractions VALUES(?,?,?,?)',
                       (session_id, operation_id, fingerprint, json.dumps(result)))
        return result


def restore_previous(store, db, identifier, revision):
    """Restore the most recent manual or still-supported predecessor, also on undo."""
    from .store import now, validate

    for change in db.execute('''SELECT record_revision, previous_payload, previous_created_at
            FROM memory_changes WHERE record_id=? AND record_revision<=? AND previous_payload IS NOT NULL
            ORDER BY record_revision DESC''', (identifier, revision)):
        payload = json.loads(change['previous_payload'])
        previous_revision = change['record_revision'] - 1
        if payload['source'] == 'auto_memory' and not db.execute(
                'SELECT 1 FROM memory_evidence WHERE record_id=? AND record_revision=?',
                (identifier, previous_revision)).fetchone():
            continue
        store._write(db, identifier, validate(payload), revision + 1, change['previous_created_at'] or now())
        db.execute('UPDATE memory_evidence SET record_revision=? WHERE record_id=? AND record_revision=?',
                   (revision + 1, identifier, previous_revision))
        return True
    return False


def _forget_withdrawn_text(db, identifier, session_id, identifiers, all_sources):
    # An unsupported old automatic value must not survive inside undo history.
    changes = db.execute('''SELECT id,previous_payload FROM memory_changes c
        WHERE record_id=? AND previous_payload IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM memory_evidence e WHERE e.record_id=c.record_id
            AND e.record_revision=c.record_revision-1)''', (identifier,)).fetchall()
    for change in changes:
        if json.loads(change['previous_payload'])['source'] == 'auto_memory':
            db.execute('UPDATE memory_changes SET previous_payload=NULL,previous_created_at=NULL WHERE id=?',
                       (change['id'],))
    # A confirmed edit belongs to the user. Its idempotent confirmation result
    # may have included quotes from the original automatically extracted value.
    drafts = db.execute('SELECT id,result FROM drafts WHERE target_id=? AND result IS NOT NULL',
                        (identifier,)).fetchall()
    for draft in drafts:
        result = json.loads(draft['result'])
        record = result.get('record') or {}
        evidence = record.get('evidence', [])
        kept = [item for item in evidence if item['session_id'] != session_id
                or (not all_sources and item['source_id'] not in identifiers)]
        if len(kept) == len(evidence):
            continue
        if kept:
            record['evidence'] = kept
        else:
            record.pop('evidence', None)
        db.execute('UPDATE drafts SET result=? WHERE id=?', (json.dumps(result, ensure_ascii=False), draft['id']))


def retract_in_transaction(store, db, session_id, identifiers, *, all_sources=False):
    """Share one rollback policy with edited-message enqueue under the writer lock."""
    if all_sources:
        # A request may have started before there was any job or source ID in
        # SQLite. Fence the session independently of all other conversations.
        db.execute('''INSERT INTO memory_session_epochs(session_id,epoch) VALUES(?,1)
                      ON CONFLICT(session_id) DO UPDATE SET epoch=epoch+1''', (session_id,))
        db.execute('DELETE FROM memory_source_epochs WHERE session_id=?', (session_id,))
        where, args = 'session_id=?', (session_id,)
        pending = db.execute('SELECT id,fields FROM drafts WHERE session=? AND result IS NULL',
                             (session_id,)).fetchall()
        for draft in pending:
            if json.loads(draft['fields']).get('source') == 'auto_memory':
                db.execute('DELETE FROM drafts WHERE id=?', (draft['id'],))
    elif identifiers:
        db.executemany('''INSERT INTO memory_source_epochs(session_id,source_id,epoch) VALUES(?,?,1)
                          ON CONFLICT(session_id,source_id) DO UPDATE SET epoch=epoch+1''',
                       [(session_id, identifier) for identifier in identifiers])
        marks = ','.join('?' for _ in identifiers)
        where, args = f'session_id=? AND source_id IN ({marks})', (session_id, *identifiers)
        for job in db.execute(f'SELECT result FROM memory_jobs WHERE {where} AND result IS NOT NULL', args):
            for draft in json.loads(job['result']).get('drafts', []):
                db.execute('DELETE FROM drafts WHERE id=? AND session=? AND result IS NULL',
                           (draft['draft_id'], session_id))
    else:
        return {'status': 'unchanged', 'revision': store._settings(db)['revision']}

    # Remove all matching evidence before deciding whether each fact has other
    # support. A full session never needs one SQL parameter per message.
    affected = [r[0] for r in db.execute(f'SELECT DISTINCT record_id FROM memory_evidence WHERE {where}', args)]
    db.execute(f'DELETE FROM memory_evidence WHERE {where}', args)
    jobs = db.execute(f"""UPDATE memory_jobs SET state='cancelled',source_text='',result=NULL,lease=NULL
                          WHERE {where} AND state!='cancelled'""", args).rowcount
    for identifier in affected:
        row = db.execute('SELECT * FROM records WHERE id=?', (identifier,)).fetchone()
        if row is None:
            continue
        _forget_withdrawn_text(db, identifier, session_id, identifiers, all_sources)
        if json.loads(row['payload'])['source'] != 'auto_memory':
            continue
        if db.execute('SELECT 1 FROM memory_evidence WHERE record_id=? AND record_revision=?',
                      (identifier, row['revision'])).fetchone():
            continue
        if not restore_previous(store, db, identifier, row['revision']):
            db.execute('DELETE FROM records WHERE id=?', (identifier,))
            db.execute('DELETE FROM terms WHERE record_id=?', (identifier,))
            store._erase_derived(db, identifier)
        db.execute('DELETE FROM drafts WHERE target_id=? AND result IS NULL', (identifier,))
    revision = store._bump(db) if affected else store._settings(db)['revision']
    return {'status': 'retracted', 'revision': revision, 'sources': jobs}
