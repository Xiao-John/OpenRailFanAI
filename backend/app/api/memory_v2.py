"""Explicit, device-local management of confirmed personal memories."""
import asyncio
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, constr, root_validator

from app.memory_v2.store import Conflict, get_store
from app.models import ChatRequest
from .local import local_mutation

router = APIRouter(prefix='/memory/v2', tags=['memory-v2'], dependencies=[Depends(local_mutation)])


class StrictModel(BaseModel):
    class Config:
        extra = 'forbid'


class Consent(StrictModel):
    confirmed: StrictBool


class SettingsChange(Consent):
    enabled: Optional[StrictBool] = None
    advanced_enabled: Optional[StrictBool] = None
    cross_session_enabled: Optional[StrictBool] = None

    @root_validator(pre=True)
    def require_switch(cls, values):
        changes = {key: values[key] for key in ('enabled', 'advanced_enabled', 'cross_session_enabled') if key in values}
        if not changes or any(value is None for value in changes.values()):
            raise ValueError('请提供要修改的记忆布尔开关')
        return values


class Retrieval(StrictModel):
    query: constr(strict=True, max_length=4000)
    session_id: Optional[constr(strict=True, min_length=1, max_length=128)] = None
    limit: StrictInt = 8
    char_budget: StrictInt = 4000


class MemoryFields(StrictModel):
    kind: Optional[Literal['preference', 'profile', 'plan', 'note']] = None
    text: Optional[constr(strict=True, min_length=1, max_length=2100)] = None
    tags: Optional[List[StrictStr]] = None
    source: Optional[constr(strict=True, max_length=100)] = None
    scope: Optional[Literal['global', 'session']] = None
    session_id: Optional[StrictStr] = None
    valid_from: Optional[StrictStr] = None
    expires_at: Optional[StrictStr] = None
    semantic_key: Optional[StrictStr] = None
    archived: Optional[StrictBool] = None


class Draft(StrictModel):
    session_id: constr(strict=True, min_length=1, max_length=128)
    operation: Literal['create', 'update', 'delete', 'archive'] = 'create'
    record_id: Optional[StrictStr] = None
    fields: MemoryFields = Field(default_factory=MemoryFields)
    expected_revision: Optional[StrictInt] = None


class Confirmation(Consent):
    session_id: constr(strict=True, min_length=1, max_length=128)
    edits: MemoryFields = Field(default_factory=MemoryFields)


class SessionSearch(StrictModel):
    query: constr(strict=True, min_length=1, max_length=500)
    current_session: Optional[StrictStr] = None
    limit: StrictInt = 5


class Undo(Consent):
    expected_revision: StrictInt
    session_id: Optional[StrictStr] = None


class SourceRetraction(StrictModel):
    session_id: constr(strict=True, min_length=1, max_length=128)
    source_ids: List[constr(strict=True, min_length=1, max_length=128)] = Field(default_factory=list, max_items=120)
    all_sources: StrictBool = False
    operation_id: Optional[constr(strict=True, min_length=1, max_length=128)] = None

    @root_validator(pre=True)
    def require_target(cls, values):
        if values.get('all_sources') is True:
            if values.get('source_ids'):
                raise ValueError('撤回整个会话时不能同时指定消息来源')
        elif 'source_ids' not in values:
            raise ValueError('请指定要撤回的消息来源')
        if 'operation_id' in values and values['operation_id'] is None:
            raise ValueError('撤回操作标识不能为空')
        return values


class AutomaticRun(ChatRequest):
    message: str = '整理待处理记忆'

    class Config:
        extra = 'forbid'


async def invoke(method, *args, **kwargs):
    def run():
        return getattr(get_store(), method)(*args, **kwargs)
    try:
        return await asyncio.to_thread(run)
    except KeyError as error:
        raise HTTPException(404, detail=str(error)) from None
    except Conflict as error:
        raise HTTPException(409, detail=str(error)) from None
    except ValueError as error:
        raise HTTPException(422, detail=str(error)) from None


def consent(confirmed):
    if confirmed is not True:
        raise HTTPException(422, detail='请明确确认此操作')


@router.get('/settings')
async def settings():
    return await invoke('settings')


@router.patch('/settings')
async def change_settings(body: SettingsChange):
    consent(body.confirmed)
    return await invoke('set_settings', **body.dict(exclude={'confirmed'}, exclude_unset=True))


@router.get('/records')
async def records(session_id: Optional[str] = None, include_archived: bool = False):
    return await invoke('list_records', session_id=session_id, include_archived=include_archived)


@router.get('/records/{record_id}')
async def record(record_id: str, session_id: Optional[str] = None):
    return await invoke('get', record_id, session_id=session_id)


@router.post('/retrieve')
async def retrieve(body: Retrieval):
    return await invoke('retrieve', **body.dict())


@router.post('/drafts')
async def propose(body: Draft):
    return await invoke('propose', **{**body.dict(), 'fields':body.fields.dict(exclude_unset=True)})


@router.post('/drafts/{draft_id}/confirm')
async def confirm(draft_id: str, body: Confirmation):
    return await invoke('confirm', body.session_id, draft_id, body.confirmed, body.edits.dict(exclude_unset=True))


@router.post('/clear')
async def clear(body: Consent):
    return await invoke('clear', body.confirmed)


@router.get('/export')
async def export():
    return await invoke('export')


@router.get('/automatic')
async def automatic_status():
    return await invoke('auto_status')


@router.post('/sources/retract')
async def retract_sources(body: SourceRetraction):
    return await invoke('retract_sources', **body.dict())


@router.post('/automatic/run')
async def automatic_run(body: AutomaticRun):
    state = await invoke('settings')
    if not state['enabled'] or not state['advanced_enabled']:
        raise HTTPException(409, '请先开启跨对话记忆和自动记忆')
    from app.memory_v2.automatic import wake
    wake(body.llm_spec())
    return await invoke('auto_status')


@router.post('/records/{record_id}/undo')
async def undo(record_id: str, body: Undo):
    consent(body.confirmed)
    return await invoke('undo_auto', record_id, body.expected_revision, session_id=body.session_id)


async def session_invoke(method, *args, **kwargs):
    state = await invoke('context_settings')
    if not state['enabled'] or not state['cross_session_enabled']:
        raise HTTPException(409, '请先开启跨对话记忆和跨对话访问')
    from app.memory_v2 import sessions
    try:
        data, revision = await asyncio.to_thread(getattr(sessions, method), *args, **kwargs)
        latest = await invoke('context_settings')
        if (not latest['enabled'] or not latest['cross_session_enabled']
                or latest['_generation'] != state['_generation']
                or not await asyncio.to_thread(sessions.still_current, revision)):
            raise HTTPException(409, '记忆设置已变更，请重新读取')
        return data
    except KeyError:
        raise HTTPException(404, '会话不存在或已删除') from None
    except Conflict:
        raise HTTPException(409, '会话记录已变更，请重新读取') from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


@router.post('/sessions/search')
async def search_sessions(body: SessionSearch):
    return await session_invoke('search', **body.dict())


@router.get('/sessions/{session_id}')
async def read_session(session_id: str, offset: int = 0, char_offset: int = 0, limit: int = 8, char_budget: int = 8000):
    return await session_invoke('read', session_id, offset=offset, char_offset=char_offset, limit=limit, char_budget=char_budget)

