"""User-triggered summaries of a fresh, revision-checked local memory snapshot."""
from app.prompts import load_text
import asyncio
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import conint, constr
from app.config import get_settings
from app.models import ChatRequest
from app.llm import client
from app.memory_v2.store import get_store
from .local import local_mutation

router = APIRouter(prefix='/memory/v2', tags=['memory-v2'], dependencies=[Depends(local_mutation)])
SYSTEM = load_text('auxiliary/memory_summary.md')


class SummaryRequest(ChatRequest):
    message: str = '总结当前个人记忆'
    session_id: Optional[constr(strict=True, min_length=1, max_length=128)] = None
    expected_revision: Optional[conint(strict=True, ge=0)] = None

    class Config:
        extra = 'forbid'


def snapshot(session_id, expected_revision):
    store = get_store()
    if not store.settings()['enabled']:
        raise HTTPException(409, '个人记忆已关闭，请先明确开启。')
    result = store.list_records(session_id=session_id)
    if expected_revision is not None and result['revision'] != expected_revision:
        raise HTTPException(409, '记忆版本已变更，请刷新后重新总结。')
    check_revision(store, result['revision'])
    return store, result


def check_revision(store, revision):
    settings = store.settings()
    if not settings['enabled'] or settings['revision'] != revision:
        raise HTTPException(409, '记忆在总结期间发生变更，已丢弃旧摘要，请重新读取。')


@router.post('/summary')
async def summary(req: SummaryRequest):
    store, data = await asyncio.to_thread(snapshot, req.session_id, req.expected_revision)
    records = data['records']
    if not records:
        await asyncio.to_thread(check_revision, store, data['revision'])
        return {'summary':'当前没有可总结的记忆。','revision':data['revision'],'records_read':0}
    settings = get_settings()
    if settings.llm_mock:
        raise HTTPException(503, '当前为演示模式，无法调用真实模型生成记忆总结。')
    payload = json.dumps(records, ensure_ascii=False)
    prompt = '请重新读取以下当前已保存的全部记忆记录，生成中文总结。\n' + payload
    max_tokens = min(1800, req.max_tokens or 1800)
    window = req.context_tokens or settings.llm_context_tokens
    if window and (len(prompt) + len(SYSTEM)) / max(.5, settings.llm_chars_per_token) + max_tokens + 500 > window:
        raise HTTPException(413, '当前模型窗口不足以完整读取记忆，请使用更大窗口或先整理记忆。')
    client.reset_run_metrics()
    token = client._ACTIVE_PROVIDER.set(req.llm_spec() or None)
    try:
        # Directly await the managed model call: cancellation propagates through
        # its HTTP lease cleanup, without detached generation tasks.
        async with asyncio.timeout(90):
            answer = await client.chat(prompt, system=SYSTEM, temperature=.2, max_tokens=max_tokens)
        await asyncio.to_thread(check_revision, store, data['revision'])
        if not answer.strip():
            raise HTTPException(502, '模型未返回记忆总结，请重试。')
        if client.was_truncated():
            raise HTTPException(502, '模型总结被截断，请调整输出预算后重试。')
        return {'summary':answer,'revision':data['revision'],'records_read':len(records)}
    except client.LLMUnavailable:
        raise HTTPException(503, '当前模型暂时无法生成记忆总结，请检查模型设置后重试。') from None
    except TimeoutError:
        raise HTTPException(504, '记忆总结超时，请稍后重试。') from None
    finally:
        client._ACTIVE_PROVIDER.reset(token)
