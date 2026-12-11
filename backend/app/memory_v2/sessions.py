"""Bounded read-only access to the client's original saved conversations."""
from hashlib import sha256
import json
from pathlib import Path

from .store import Conflict, session, terms

MAX_BYTES = 32 * 1024 * 1024


def state_path():
    from app.config import get_settings
    from app.data.dict import db_path
    configured = getattr(get_settings(), 'session_state_path', '')
    return Path(configured) if configured else db_path().parent / 'state.json'


def stamp():
    try:
        stat = state_path().stat()
        return (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    except FileNotFoundError:
        return None


def snapshot():
    path = state_path()
    before = stamp()
    if before is None:
        return [], None
    if before[1] > MAX_BYTES:
        raise ValueError('会话记录超过本次可读取大小')
    try:
        with path.open('rb') as source:
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('会话记录超过本次可读取大小')
        state = json.loads(raw)
        rows = state.get('railfan_conversations_v1', [])
        rows = json.loads(rows) if isinstance(rows, str) else rows
        if not isinstance(rows, list):
            raise ValueError()
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError, ValueError):
        raise ValueError('无法读取本机已保存的会话记录') from None
    # An atomic replacement may update unrelated settings while this descriptor
    # is read. Validate only disclosed session contents at publication time.
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str):
            continue
        messages = []
        for index, message in enumerate(row.get('messages', []) if isinstance(row.get('messages'), list) else []):
            if not isinstance(message, dict) or message.get('role') not in ('user', 'assistant') or not isinstance(message.get('content'), str):
                continue
            meta = message.get('meta') if isinstance(message.get('meta'), dict) else {}
            # Only original message text and its source identifiers cross this
            # boundary; settings, credentials, attachments and thinking stay out.
            content = message['content']
            identifier = message.get('id') or meta.get('message_id')
            if not isinstance(identifier, str) or not identifier:
                identifier = 'legacy-' + sha256(json.dumps([row['id'], index, message['role'], content], ensure_ascii=False).encode()).hexdigest()[:24]
            messages.append({'id': identifier[:128], 'role': message['role'], 'content': content,
                             'created_at': message.get('createdAt') or meta.get('created_at')})
        result.append({'session_id': row['id'], 'title': str(row.get('title', '未命名对话'))[:160],
                       'created_at': row.get('createdAt'), 'updated_at': row.get('updatedAt'), 'messages': messages})
    return result, before


def fingerprints(rows, identifiers):
    selected = set(identifiers)
    return {row['session_id']: sha256(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            for row in rows if row['session_id'] in selected}


def still_current(revisions):
    if not revisions:
        return True
    try:
        rows, _ = snapshot()
    except (ValueError, Conflict):
        return False
    return fingerprints(rows, revisions) == revisions


def search(query, *, current_session=None, limit=5):
    if not isinstance(query, str) or not query.strip() or len(query) > 500 or type(limit) is not int or not 1 <= limit <= 5:
        raise ValueError('会话检索参数无效')
    rows, revision = snapshot()
    requested = terms(query)
    hits = []
    for row in rows:
        if row['session_id'] == current_session:
            continue
        matched = []
        score = len(requested & terms(row['title'])) * 2
        for offset, message in enumerate(row['messages']):
            overlap = len(requested & terms(message['content']))
            if query.lower() in message['content'].lower():
                overlap += 10
            if overlap:
                text = message['content']
                at = text.lower().find(query.lower())
                if at < 0:
                    at = next((text.lower().find(term) for term in sorted(requested) if term in text.lower()), 0)
                start = max(0, at - 50)
                matched.append((overlap, {'message_id': message['id'], 'offset': offset, 'role': message['role'],
                                         'excerpt': text[start:start + 320], 'excerpt_truncated': start > 0 or len(text) > start + 320}))
        if matched:
            score += max(item[0] for item in matched)
        if score:
            matched.sort(key=lambda item: -item[0])
            hits.append((score, {k: v for k, v in row.items() if k != 'messages'} | {
                'message_count': len(row['messages']), 'matches': [hit for _, hit in matched[:2]],
            }))
    hits.sort(key=lambda item: (-item[0], item[1]['session_id']))
    selected = [hit for _, hit in hits[:limit]]
    return {'available': revision is not None, 'sessions': selected, 'truncated': len(hits) > limit}, fingerprints(rows, [r['session_id'] for r in selected])


def read(session_id, *, offset=0, char_offset=0, limit=8, char_budget=8000):
    session(session_id)
    if any(type(v) is not int for v in (offset, char_offset, limit, char_budget)) or offset < 0 or char_offset < 0 or not 1 <= limit <= 12 or not 500 <= char_budget <= 12000:
        raise ValueError('会话分页参数无效')
    rows, revision = snapshot()
    row = next((r for r in rows if r['session_id'] == session_id), None)
    if row is None:
        raise KeyError('会话不存在或已删除')
    messages = row['messages']
    if offset > len(messages) or (offset == len(messages) and char_offset):
        raise ValueError('会话分页位置无效')
    selected, used, index, position = [], 0, offset, char_offset
    while index < len(messages) and len(selected) < limit:
        original = messages[index]
        if position > len(original['content']):
            raise ValueError('消息分页位置无效')
        overhead = len(json.dumps({k: v for k, v in original.items() if k != 'content'}, ensure_ascii=False)) + 100
        remaining = char_budget - used - overhead
        if remaining <= 0:
            break
        content = original['content'][position:position + remaining]
        selected.append({**original, 'content': content, 'offset': index, 'char_offset': position,
                         'content_truncated': position > 0 or position + len(content) < len(original['content'])})
        used += overhead + len(content)
        if position + len(content) < len(original['content']):
            position += len(content)
            break
        index += 1
        position = 0
    return {k: v for k, v in row.items() if k != 'messages'} | {
        'messages': selected, 'message_count': len(messages), 'truncated': index < len(messages),
        'next_offset': index if index < len(messages) else None, 'next_char_offset': position,
        'meaning': 'original_saved_session_text',
    }, fingerprints(rows, [session_id])
