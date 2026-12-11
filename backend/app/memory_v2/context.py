"""Request-local memory selected from the device store, never from client text."""
from app.prompts import load_text
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import json

_REQUEST = ContextVar('memory_request', default=None)
_SNAPSHOT = ContextVar('memory_snapshot', default=None)
_SESSIONS = ContextVar('memory_session_sources', default=None)


@contextmanager
def memory_request(query, session_id=None, exclude_ids=(), source_id=None, source_guard=None):
    token = _REQUEST.set((query, session_id, tuple(exclude_ids), source_id, source_guard) if query is not None else None)
    snapshot = _SNAPSHOT.set(None)
    sessions = _SESSIONS.set(None)
    try:
        yield
    finally:
        _SNAPSHOT.reset(snapshot)
        _SESSIONS.reset(sessions)
        _REQUEST.reset(token)


async def prepare(include_records=True):
    request = _REQUEST.get()
    if request is None:
        return None
    from .store import get_store
    def read():
        from .advanced_store import digest
        query, session, excluded, source_id, guard = request
        store = get_store()
        source_id = source_id or (digest(session + '\n' + query) if session else None)
        if session and guard is None:
            guard = store.source_guard(session, source_id)
        if not include_records:
            result = {**store.context_settings(), "records":[], "refs":[]}
        else:
            result = store.retrieve(query, session_id=session, exclude_ids=list(excluded), limit=8, char_budget=4000, context_snapshot=True)
        if session:
            result['_source'] = {'session_id': session, 'source_id': source_id, 'guard': guard}
        return result
    result = await asyncio.to_thread(read)
    _SNAPSHOT.set(result)
    return result


def excluded_ids():
    request = _REQUEST.get()
    return list(request[2]) if request else []


def observed_records(records):
    snapshot = _SNAPSHOT.get()
    if snapshot is None or snapshot.get('stale'):
        return
    combined = {r['id']:r for r in snapshot.get('provided', snapshot.get('records', []))}
    combined.update({r['id']:r for r in records})
    _SNAPSHOT.set({**snapshot, 'provided':list(combined.values())})


def observed_sessions(revision, refs):
    if _SNAPSHOT.get() is None:
        return
    previous = _SESSIONS.get()
    revisions = dict((previous or {}).get('revision', {}))
    if any(identifier in revisions and revisions[identifier] != value for identifier, value in revision.items()):
        _SNAPSHOT.set({**_SNAPSHOT.get(), 'stale': True, 'records': [], 'refs': []})
    revisions.update(revision)
    _SESSIONS.set({'revision': revisions, 'refs': list(dict.fromkeys([*(previous or {}).get('refs', []), *refs]))})


async def finish_turn(llm=None):
    request, snapshot = _REQUEST.get(), _SNAPSHOT.get()
    if not request or not snapshot or snapshot.get('stale') or not snapshot['enabled'] or not snapshot.get('advanced_enabled'):
        return
    query, session, excluded, source_id, _ = request
    if not session or excluded:
        return
    from .store import get_store
    from .advanced_store import digest
    store = get_store()
    queued = await asyncio.to_thread(store.enqueue_auto, session, source_id or digest(session + '\n' + query), query,
                                    expected_source=(snapshot.get('_source') or {}).get('guard'))
    if queued is None:
        return
    from .automatic import wake
    wake(llm)


async def still_current(extra_records=()):
    snapshot = _SNAPSHOT.get()
    if snapshot is None:
        return True
    if snapshot.get("stale"):
        return False
    from .store import get_store
    store = get_store()
    records = [*snapshot.get('provided', snapshot.get('records', [])), *extra_records]
    request = _REQUEST.get()
    current = await asyncio.to_thread(store.context_current, snapshot, records, request[1] if request else None)
    sessions = _SESSIONS.get()
    from .sessions import still_current as sessions_current
    sessions_changed = sessions is not None and not await asyncio.to_thread(sessions_current, sessions['revision'])
    if current and not sessions_changed:
        return True
    latest = await asyncio.to_thread(store.context_settings)
    _SNAPSHOT.set({**latest, 'records':[], 'refs':[], 'stale':True})
    return False


def receipt():
    snapshot = _SNAPSHOT.get()
    if snapshot is None:
        return {'mode':'off','enabled':False,'refs':[]}
    return {'mode':'local','enabled':snapshot['enabled'],'revision':snapshot['revision'],
            'automatic_enabled': snapshot['enabled'] and snapshot.get('advanced_enabled', False),
            'cross_session_enabled': snapshot['enabled'] and snapshot.get('cross_session_enabled', False),
            'session_refs': [] if snapshot.get('stale') else (_SESSIONS.get() or {}).get('refs', []),
            'refs':[{'id':r['id'],'revision':r['revision'],'kind':r['kind'],'source':r['source']}
                    for r in snapshot.get('provided', snapshot.get('records',[]))],
            'stale':snapshot.get('stale',False), 'meaning':'provided_to_model_context'}


def memory_prompt():
    snapshot = _SNAPSHOT.get()
    if not snapshot or not snapshot['enabled'] or not snapshot.get('records'):
        return ''
    records = [{k:r.get(k) for k in ('id','revision','kind','text','source','valid_from','expires_at')}
               for r in snapshot['records']]
    return ('\n' + load_text('context/memory.md') + '\n'
            + json.dumps(records,ensure_ascii=False,separators=(',',':')) + '\n')
