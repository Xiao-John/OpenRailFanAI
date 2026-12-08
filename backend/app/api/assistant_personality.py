"""Explicit local editor API for the assistant's personality.md document."""
import asyncio
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, StrictBool, conint, constr
from app.assistant_personality.store import Conflict, MAX_BYTES, get_store
from app.assistant_profile.store import get_store as get_profile_store
from app.config import get_settings
from app.llm import client
from app.models import ChatRequest
from .local import local_mutation

router = APIRouter(prefix='/assistant/personality', tags=['assistant-personality'],
                   dependencies=[Depends(local_mutation)])

_REFINE_SYSTEM = (
    "你正在帮用户维护铁路助手的 personality.md（交流风格与行为偏好配置文件）。\n"
    "要求：\n"
    "1. 仔细阅读当前 personality.md 的全部小节和已有规则，将用户提出的新风格要求或特殊指示**自然融合到最合适的小节中**；\n"
    "2. 若新要求与旧条目冲突，直接更新或替换旧条目；**严禁机械地直接追加在文件末尾**；\n"
    "3. 保留原有的有效设定与清晰 Markdown 结构，行文简洁克制；\n"
    "4. 只输出修改后的完整 personality.md Markdown 正文，不要用 ``` 代码块包裹，不要输出任何前言或解释。"
)
_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*?)\n```\s*$", re.S | re.I)


class Confirmation(BaseModel):
    expected_revision: conint(strict=True, ge=0)
    confirmed: StrictBool

    class Config:
        extra = 'forbid'


class SaveRequest(Confirmation):
    content: constr(strict=True, min_length=1, max_length=MAX_BYTES)


class RefineRequest(ChatRequest):
    message: str = '更新助手人格设定'
    instruction: constr(strict=True, min_length=1, max_length=1200)
    expected_revision: Optional[conint(strict=True, ge=0)] = None
    confirmed: StrictBool = True

    class Config:
        extra = 'forbid'


def invoke(method, *args):
    try:
        return getattr(get_store(), method)(*args)
    except Conflict as exc:
        raise HTTPException(409, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None


@router.get('')
def current(response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return invoke('get')


@router.put('')
def save(body: SaveRequest, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return invoke('save', body.content, body.expected_revision, body.confirmed)


@router.post('/reset')
def reset(body: Confirmation, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return invoke('reset', body.expected_revision, body.confirmed)


@router.post('/refine')
async def refine(req: RefineRequest, response: Response):
    """Read current personality.md, ask the active LLM to merge the user's style instruction, and save."""
    response.headers['Cache-Control'] = 'no-store'
    instruction = req.instruction.strip()
    if not instruction:
        raise HTTPException(422, detail='请输入希望助手具备的风格或特殊指示。')
    if not req.confirmed:
        raise HTTPException(422, detail='需要明确确认才能修改 personality.md。')

    doc = await asyncio.to_thread(invoke, 'get')
    if req.expected_revision is not None and doc['revision'] != req.expected_revision:
        raise HTTPException(409, detail='personality.md 已被其他操作更新，请刷新后重试。')
    settings = get_settings()
    if settings.llm_mock:
        raise HTTPException(503, detail='当前为演示模式，请先配置真实模型后再使用智能融合改写。')

    assistant_name = (await asyncio.to_thread(lambda: get_profile_store().get().get('name'))) or '叶芃'
    prompt = (
        f"助手名称：{assistant_name}\n\n"
        f"【用户的新风格要求 / 特殊指示】\n{instruction}\n\n"
        f"【当前 personality.md 全文】\n{doc['content']}"
    )
    max_tokens = min(2400, req.max_tokens or 2400)
    client.reset_run_metrics()
    token = client._ACTIVE_PROVIDER.set(req.llm_spec() or None)
    try:
        async with asyncio.timeout(90):
            merged = await client.chat(prompt, system=_REFINE_SYSTEM, temperature=0.2, max_tokens=max_tokens, no_think=True)
    except client.LLMUnavailable:
        raise HTTPException(503, detail='当前模型暂时不可用，请检查模型设置后重试。') from None
    except TimeoutError:
        raise HTTPException(504, detail='融合改写 personality.md 超时，请稍后重试。') from None
    finally:
        client._ACTIVE_PROVIDER.reset(token)

    cleaned = (merged or '').strip()
    fence_match = _FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    if not cleaned:
        raise HTTPException(502, detail='模型未返回有效的 personality.md 内容，原文件已保留。')
    if len(cleaned.encode('utf-8')) > MAX_BYTES:
        raise HTTPException(422, detail='改写后的 personality.md 超过体积上限，请精简指示后重试。')
    return await asyncio.to_thread(invoke, 'save', cleaned, doc['revision'], True)
