"""Explicit, device-local management of confirmed personal memories."""
import asyncio
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, constr

from app.memory_v2.store import Conflict, get_store
from .local import local_mutation

router = APIRouter(prefix='/memory/v2', tags=['memory-v2'], dependencies=[Depends(local_mutation)])


class StrictModel(BaseModel):
    class Config:
        extra = 'forbid'


class Consent(StrictModel):
    confirmed: StrictBool


class SettingsChange(Consent):
    enabled: StrictBool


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
    return await invoke('set_enabled', body.enabled)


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

