"""Resolve a presentation profile once per turn; remote requests get the default."""
import asyncio
from copy import deepcopy
from contextlib import contextmanager
from contextvars import ContextVar
from .store import default_profile, get_store

_LOCAL = ContextVar('assistant_profile_local', default=False)
_STATE = ContextVar('assistant_profile_snapshot', default=None)


@contextmanager
def profile_scope(local, state=None):
    token = _LOCAL.set(local is True)
    snapshot_token = _STATE.set(state if state is not None else {})
    try:
        yield
    finally:
        _STATE.reset(snapshot_token)
        _LOCAL.reset(token)


async def snapshot():
    state = _STATE.get()
    if state is not None and 'profile' in state:
        return deepcopy(state['profile'])
    profile = await asyncio.to_thread(lambda: get_store().get()) if _LOCAL.get() else default_profile()
    if state is not None:
        state['profile'] = deepcopy(profile)
    return profile
