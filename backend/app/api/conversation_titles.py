"""按需生成短标题；不保存对话，也不借用跨对话记忆。"""
from app.prompts import load_text
import json
import re
from fastapi import APIRouter, HTTPException
from app.models import ChatRequest
from app.llm import client
from app.config import get_settings

router = APIRouter(prefix='/conversations', tags=['conversation-title'])


@router.post('/title')
async def title(req: ChatRequest):
    if get_settings().llm_mock:
        raise HTTPException(503, '演示模式不生成模型标题')
    history = req.history[:6]
    if not history or sum(len(m.content) for m in history) > 8000:
        raise HTTPException(422, '标题资料为空或过长')
    token = client._ACTIVE_PROVIDER.set(req.llm_spec() or None)
    client.reset_run_metrics()
    try:
        value = await client.chat(json.dumps([{'role': m.role, 'content': m.content} for m in history], ensure_ascii=False),
            system=load_text('auxiliary/conversation_title.md'),
            temperature=.2, max_tokens=96)
        value = value.strip().strip('"“”「」')
        if not value or len(value) > 24 or '\n' in value or client.was_truncated() or re.search(r'(?i)sk-|ghp_|github_pat_|\d{8,}', value):
            raise HTTPException(502, '模型未返回合适标题')
        return {'title': value, 'usage': client.get_run_metrics()}
    except client.LLMUnavailable:
        raise HTTPException(503, '当前模型暂时无法生成标题') from None
    finally:
        client._ACTIVE_PROVIDER.reset(token)
