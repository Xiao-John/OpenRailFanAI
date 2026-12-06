"""Request-local memory selected from the device store, never from client text."""
from app.prompts import load_text
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import json

_REQUEST = ContextVar('memory_request', default=None)
_SNAPSHOT = ContextVar('memory_snapshot', default=None)


@contextmanager
def memory_request(query, session_id=None, exclude_ids=()):
    token = _REQUEST.set((query, session_id, tuple(exclude_ids)) if query is not None else None)
    snapshot = _SNAPSHOT.set(None)
    try:
        yield
    finally:
        _SNAPSHOT.reset(snapshot)
        _REQUEST.reset(token)


async def prepare(include_records=True):
    request = _REQUEST.get()
    if request is None:
        return None
    from .store import get_store
    def read():
        query, session, excluded = request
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
    if not expired and latest['revision'] == snapshot['revision'] and latest['enabled'] == snapshot['enabled']:
        return True
    _SNAPSHOT.set({**latest, 'records':[], 'refs':[], 'stale':True})
    return False


def receipt():
    snapshot = _SNAPSHOT.get()
    if snapshot is None:
        return {'mode':'off','enabled':False,'refs':[]}
    return {'mode':'local','enabled':snapshot['enabled'],'revision':snapshot['revision'],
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
