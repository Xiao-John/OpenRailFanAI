from contextlib import contextmanager
from contextvars import ContextVar

_session = ContextVar('raillog_session', default=None)


def current_session():
    return _session.get()


def validate_session(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128 or any(ord(c) < 32 for c in value):
        raise ValueError('需要有效的会话标识')
    return value


@contextmanager
def session_context(session_id):
    token = _session.set(session_id)
    try:
        yield
    finally:
        _session.reset(token)
