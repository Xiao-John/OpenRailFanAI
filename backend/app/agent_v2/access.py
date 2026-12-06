"""Request-scoped access to local device records; snapshots grant no authority."""
from contextlib import contextmanager
from contextvars import ContextVar

_local = ContextVar('agent_local_capabilities', default=False)
_memory = ContextVar('agent_memory_enabled', default=False)


def set_memory_enabled(enabled):
    _memory.set(enabled is True)


@contextmanager
def local_capabilities(allowed: bool):
    token = _local.set(allowed is True)
    try:
        yield
    finally:
        _local.reset(token)


def permitted(name: str) -> bool:
    if name.startswith('memory_'):
        return _local.get() and _memory.get()
    return not name.startswith('raillog_') or _local.get()
