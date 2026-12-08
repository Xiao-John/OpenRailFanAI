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
def memory_request(query, session_id=None, exclude_ids=(), source_id=None):
    token = _REQUEST.set((query, session_id, tuple(exclude_ids), source_id) if query is not None else None)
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
        query, session, excluded, _ = request
        if not include_records:
            return {**get_store().settings(), "records":[], "refs":[]}
        return get_store().retrieve(query, session_id=session, exclude_ids=list(excluded), limit=8, char_budget=4000)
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
    if previous and previous['revision'] != revision:
        _SNAPSHOT.set({**_SNAPSHOT.get(), 'stale': True, 'records': [], 'refs': []})
    _SESSIONS.set({'revision': revision, 'refs': list(dict.fromkeys([*(previous or {}).get('refs', []), *refs]))})


async def finish_turn(llm=None):
    request, snapshot = _REQUEST.get(), _SNAPSHOT.get()
    if not request or not snapshot or snapshot.get('stale') or not snapshot['enabled'] or not snapshot.get('advanced_enabled'):
        return
    query, session, excluded, source_id = request
    if not session or excluded:
        return
    from .store import get_store
    from .advanced_store import digest
    store = get_store()
    await asyncio.to_thread(store.enqueue_auto, session, source_id or digest(session + '\n' + query), query)
    from .automatic import wake
    wake(llm)


async def still_current(extra_records=()):
    snapshot = _SNAPSHOT.get()
    if snapshot is None:
        return True
    if snapshot.get("stale"):
        return False
    from .store import get_store
    latest = await asyncio.to_thread(lambda: get_store().settings())
    from .store import now
    instant = now()
    expired = any(r.get('expires_at') and r['expires_at'] <= instant for r in [*snapshot.get('provided', snapshot.get('records', [])), *extra_records])
    sessions = _SESSIONS.get()
    from .sessions import stamp
    sessions_changed = sessions is not None and await asyncio.to_thread(stamp) != sessions['revision']
    if not expired and not sessions_changed and latest['revision'] == snapshot['revision'] and latest['enabled'] == snapshot['enabled']:
        return True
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
