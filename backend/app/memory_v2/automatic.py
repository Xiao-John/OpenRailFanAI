"""Managed background extraction; durable work resumes with available BYOK config."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

from app.llm import client
from app.prompts import load_text
from .store import get_store, Conflict

_tasks = {}


async def process_one(store, llm=None):
    job = await asyncio.to_thread(store.claim_auto)
    if job is None:
        return False
    token = client._ACTIVE_PROVIDER.set(llm or None)
    client.reset_run_metrics()
    try:
        existing = await asyncio.to_thread(store.retrieve, job['source_text'][:4000], session_id=job['session_id'])
        from .store import now
        submitted = datetime.fromisoformat(job['created_at']).astimezone(timezone(timedelta(hours=8))).isoformat()
        payload = json.dumps({'submitted_at': submitted, 'time_zone': 'Asia/Shanghai', 'now': now(), 'user_message': job['source_text'],
                              'related_memories': existing['records']}, ensure_ascii=False)
        from app.config import get_settings
        settings = get_settings()
        window = (llm or {}).get('context_tokens') or settings.llm_context_tokens
        system = load_text('auxiliary/auto_memory.md')
        if window and (len(payload) + len(system)) / max(.5, settings.llm_chars_per_token) + 1800 > window:
            raise ValueError('记忆提取上下文超出模型窗口')
        async with asyncio.timeout(35):
            answer = await client.chat(payload, system=system, temperature=0, max_tokens=1600, no_think=True)
        if client.was_truncated():
            raise ValueError('记忆提取结果不完整')
        result = json.loads(answer)
        if not isinstance(result, dict) or set(result) != {'memories'}:
            raise ValueError('记忆提取格式无效')
        await asyncio.to_thread(store.apply_auto, job['id'], job['lease'], result['memories'])
    except asyncio.CancelledError:
        await asyncio.to_thread(store.fail_auto, job['id'], job['lease'])
        raise
    except Conflict:
        pass  # A closed setting, edited message or clear invalidated this lease.
    except Exception:
        # Durable state contains no credential, model exception or raw response.
        await asyncio.to_thread(store.fail_auto, job['id'], job['lease'])
    finally:
        client._ACTIVE_PROVIDER.reset(token)
    return True


def wake(llm=None):
    from app.config import get_settings
    if get_settings().llm_mock:
        return
    store = get_store()
    key = (asyncio.get_running_loop(), str(store.path.resolve()))
    if key in _tasks and not _tasks[key].done():
        return

    async def run():
        try:
            # Bound cost per completed chat. Unfinished/retry work remains on
            # disk and resumes after the next request supplies model access.
            for _ in range(3):
                if not await process_one(store, llm):
                    break
        finally:
            _tasks.pop(key, None)

    _tasks[key] = asyncio.create_task(run(), name='personal-memory-extraction')


async def shutdown():
    tasks = [task for (loop, _), task in list(_tasks.items()) if loop is asyncio.get_running_loop()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
