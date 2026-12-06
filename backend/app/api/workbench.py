"""Zero-model workbench endpoints over the shared Agent capabilities."""
from __future__ import annotations

import asyncio
from typing import Optional
from fastapi import APIRouter, Body, HTTPException, Query, Request
from app.agent_v2 import tools

router = APIRouter(tags=['workbench'])


async def invoke(name: str, arguments: dict) -> dict:
    try:
        arguments = tools.validate(name, arguments)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    try:
        with tools.execution_scope():
            async with asyncio.timeout(90):
                return await tools.execute(name, arguments)
    except TimeoutError:
        return tools.failure('查询超时，请稍后重试', name)


@router.get('/station-screen')
async def station_screen(station: str = Query(..., min_length=1, max_length=500), date: Optional[str] = None,
                         window_start: Optional[str] = None, window_end: Optional[str] = None,
                         direction: str = 'all', after_time: Optional[str] = None, before_time: Optional[str] = None,
                         train_type: Optional[str] = None, limit: int = Query(15, ge=1, le=100),
                         align_now: bool = True, include_route: bool = False):
    return await invoke('station_screen', {k: v for k, v in locals().items() if v is not None})


@router.get('/rail-route')
async def rail_route(from_station: Optional[str] = None, to_station: Optional[str] = None,
                     mode: str = 'shortest', line_name: Optional[str] = None, line: Optional[str] = None):
    return await invoke('rail_route_mileage', {k: v for k, v in locals().items() if v is not None})


@router.post('/spotting-window')
async def spotting_window(arguments: dict = Body(...)):
    return await invoke('build_spotting_window', arguments)


@router.post('/rail-transfer')
async def rail_transfer(arguments: dict = Body(...)):
    return await invoke('plan_rail_transfer', arguments)


@router.post('/capabilities/{name}')
async def capability(name: str, request: Request, arguments: dict = Body(...),
                     session_id: Optional[str] = Query(None, min_length=1, max_length=128)):
    """Session metadata stays outside tool arguments; confirmations have separate routes."""
    try:
        arguments = tools.validate(name, arguments)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None
    if name.startswith(('raillog_', 'memory_')):
        from app.api.local import local_mutation
        from app.raillog.context import session_context, validate_session
        local_mutation(request)
        if name in {'raillog_propose_entry', 'memory_propose'}:
            try:
                session_id = validate_session(session_id)
            except ValueError as exc:
                raise HTTPException(422, detail=str(exc)) from None
        with session_context(session_id):
            return await invoke(name, arguments)
    return await invoke(name, arguments)
