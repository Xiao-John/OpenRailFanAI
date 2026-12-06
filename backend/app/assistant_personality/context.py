"""Resolve a local personality snapshot once per turn, with default remote scope."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from .store import default_snapshot, get_store

_LOCAL = ContextVar('assistant_personality_local', default=False)
_STATE = ContextVar('assistant_personality_snapshot', default=None)


@contextmanager
def personality_scope(local, state=None):
    local_token = _LOCAL.set(local is True)
    state_token = _STATE.set(state if state is not None else {})
    try:
        yield
    finally:
        _STATE.reset(state_token)
        _LOCAL.reset(local_token)


async def snapshot():
    state = _STATE.get()
    if state is not None and 'personality' in state:
        return deepcopy(state['personality'])
    result = await asyncio.to_thread(lambda: get_store().get()) if _LOCAL.get() else default_snapshot()
    if state is not None:
        state['personality'] = deepcopy(result)
    return result
