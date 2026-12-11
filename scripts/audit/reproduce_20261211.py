#!/usr/bin/env python3
"""Read-only v2.2.1 audit reproductions. All data and model responses are fixtures."""
import asyncio
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
from starlette.datastructures import URL
from app.api import chat
from app.agent_v2 import runtime
from app.memory_v2 import capabilities, sessions, store as memory_store
from app.models import ChatRequest


class Request:
    client = SimpleNamespace(host='127.0.0.1')
    url = URL('http://localhost/api/chat')
    headers = {}


def make_store(folder):
    result = memory_store.Store(folder / 'memory.db')
    result.set_settings(enabled=True, advanced_enabled=True, cross_session_enabled=True)
    return result


def save_auto(store, source_id, quote, **extra):
    job_id = store.enqueue_auto('chat-a', source_id, quote)
    job = store.claim_auto()
    assert job and job['id'] == job_id
    value = {'kind': 'preference', 'text': '用户通常喜欢靠窗座位',
             'evidence': quote, 'semantic_key': 'travel.seat.preference', **extra}
    return store.apply_auto(job['id'], job['lease'], [value])


async def unrelated_state_change(folder):
    store = make_store(folder)
    state = folder / 'state.json'
    saved = {'railfan_conversations_v1': json.dumps([{'id': 'old-chat', 'title': '北京南',
             'messages': [{'id': 'old-message', 'role': 'user', 'content': '我以前去过北京南'}]}], ensure_ascii=False)}
    state.write_text(json.dumps(saved, ensure_ascii=False))
    count = 0
    async def model(messages, schemas, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            yield {'type': 'turn', 'tool_calls': [{'id': 'read', 'name': 'memory_session_read', 'arguments': {'session_id': 'old-chat'}}], 'answer': '', 'usage_available': True}
        else:
            # Change only a theme setting. Referenced historical text is identical.
            saved['railfan_theme'] = 'dark'
            state.write_text(json.dumps(saved, ensure_ascii=False))
            yield {'type': 'turn', 'tool_calls': [], 'answer': '根据历史对话，你曾提到北京南。', 'usage_available': True}
    with ExitStack() as stack:
        for module in (memory_store, capabilities):
            stack.enter_context(patch.object(module, 'get_store', return_value=store))
        stack.enter_context(patch.object(sessions, 'state_path', return_value=state))
        stack.enter_context(patch.object(runtime.client, 'stream_agent_turn', side_effect=model))
        stack.enter_context(patch.dict('os.environ', {'APP_VARIANT': 'main', 'LLM_MOCK': 'true'}))
        result = await chat.chat(ChatRequest(message='以前说过北京南吗', session_id='chat-a', memory_mode='local'), Request())
    assert result['error'] and result['memory_context']['stale']
    return {'model_rounds': count, 'error': result['error'], 'stale': result['memory_context']['stale'], 'referenced_text_changed': False}


async def automatic_write_during_chat(folder):
    store = make_store(folder)
    store.enqueue_auto('chat-a', 'previous-message', '我通常喜欢靠窗座位')
    job = store.claim_auto()
    async def model(*args, **kwargs):
        store.apply_auto(job['id'], job['lease'], [{'kind': 'preference', 'text': '用户通常喜欢靠窗座位',
            'evidence': '我通常喜欢靠窗座位', 'semantic_key': 'travel.seat.preference'}])
        yield {'type': 'turn', 'tool_calls': [], 'answer': '这里是对当前提问的正常回答。', 'usage_available': True}
    with ExitStack() as stack:
        for module in (memory_store, capabilities):
            stack.enter_context(patch.object(module, 'get_store', return_value=store))
        stack.enter_context(patch.object(runtime.client, 'stream_agent_turn', side_effect=model))
        stack.enter_context(patch.dict('os.environ', {'APP_VARIANT': 'main', 'LLM_MOCK': 'true'}))
        result = await chat.chat(ChatRequest(message='介绍一下铁路摄影', session_id='chat-b', memory_mode='local'), Request())
    assert result['error'] and result['memory_context']['stale'] and not result['memory_context']['refs']
    return {'error': result['error'], 'stale': result['memory_context']['stale'], 'original_provided_records': 0,
            'concurrent_change': 'unrelated automatic preference insert'}


def edited_android_source(folder):
    store = make_store(folder)
    save_auto(store, 'original-message-id', '我通常喜欢靠窗座位')
    # editUserMessage builds a replay with only message/attachments. submitQuery
    # therefore assigns a fresh UUID instead of reusing the original source ID.
    edited = '我通常喜欢靠过道座位'
    result = save_auto(store, 'fresh-id-assigned-by-android-edit', edited, text='用户通常喜欢靠过道座位')
    records = store.list_records()['records']
    assert records[0]['text'] == '用户通常喜欢靠窗座位' and result['drafts']
    return {'after_edit_active_memory': records[0]['text'], 'visible_message': edited,
            'conflict_drafts': len(result['drafts']), 'old_source_retained': records[0]['evidence'][0]['source_id']}


def renewed_plan(folder):
    store = make_store(folder)
    first = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    extended = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    quote = '我周末打算去北京南拍车'
    fields = {'kind': 'plan', 'text': '周末去北京南拍车', 'semantic_key': 'plan.photography', 'scope': 'session'}
    save_auto(store, 'plan-first', quote, **fields, expires_at=first)
    result = save_auto(store, 'plan-renewal', '我现在把周末去北京南拍车的计划延期一周', **fields, expires_at=extended, replace=True)
    row = store.list_records(session_id='chat-a')['records'][0]
    assert row['expires_at'] == first and row['expires_at'] != extended and result['saved']
    return {'original_expiry': first, 'requested_expiry': extended, 'actual_expiry': row['expires_at'],
            'returned_as_saved': True, 'record_revision': row['revision']}


async def main():
    result = {'head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
              'data': 'temporary fixtures only; Android edit source mapping follows audited client code', 'reproductions': {}}
    with tempfile.TemporaryDirectory(prefix='orfa-review-') as temporary:
        folder = Path(temporary)
        for name, fn in [('cross_session_theme_change', unrelated_state_change), ('automatic_write_interrupts_chat', automatic_write_during_chat),
                         ('edited_message_loses_source_id', edited_android_source), ('renewed_plan_expiry', renewed_plan)]:
            current = folder / name
            current.mkdir()
            value = fn(current)
            result['reproductions'][name] = await value if asyncio.iscoroutine(value) else value
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
