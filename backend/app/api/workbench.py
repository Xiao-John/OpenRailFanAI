"""Zero-model workbench endpoints over the shared Agent capabilities."""
from __future__ import annotations

import asyncio
from typing import Literal, Optional
from fastapi import APIRouter, Body, HTTPException, Query, Request, Response
from app.agent_v2 import tools
from app.data import data_export, photo_spots, rail_graph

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


@router.get('/rail-news')
async def rail_news(channel: str = 'all', keyword: Optional[str] = None,
                    limit: int = Query(10, ge=1, le=20), refresh: bool = False):
    return await invoke('rail_news', {k: v for k, v in locals().items() if v is not None})


@router.get('/rail-route')
async def rail_route(from_station: Optional[str] = None, to_station: Optional[str] = None,
                     mode: str = 'shortest', line_name: Optional[str] = None, line: Optional[str] = None,
                     via_stations: Optional[list[str]] = Query(None)):
    return await invoke('rail_route_mileage', {k: v for k, v in locals().items() if v is not None})


@router.post('/rail-route/spots')
async def rail_route_spots(arguments: dict = Body(...)):
    """Only user-selected route nodes are matched, without additional network queries."""
    if set(arguments) - {'stations', 'lines', 'limit'}:
        raise HTTPException(422, detail='沿线机位查询参数无效')
    stations = arguments.get('stations')
    lines = arguments.get('lines', [])
    limit = arguments.get('limit', 24)
    if (not isinstance(stations, list) or not 1 <= len(stations) <= 1024 or
            not isinstance(lines, list) or len(lines) > 1024 or
            type(limit) is not int or not 1 <= limit <= 60 or
            any(not isinstance(s, str) or not s.strip() or len(s) > 64 for s in stations + lines)):
        raise HTTPException(422, detail='请核对沿途车站和线路，每次最多查询 1024 个节点')
    return await asyncio.to_thread(photo_spots.route_spots, [s.strip() for s in stations],
                                  [s.strip() for s in lines], limit)


@router.get('/rail-route/suggestions')
async def route_suggestions(q: str = Query(..., min_length=1, max_length=64),
                            kind: Literal['station', 'line'] = 'station',
                            limit: int = Query(6, ge=1, le=20)):
    """Suggest literal names from the installed route index. Never look up partial input online."""
    return {'suggestions': await asyncio.to_thread(rail_graph.route_suggestions, q, kind=kind, limit=limit)}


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


@router.get('/data-export/datasets')
async def list_export_datasets():
    return {'datasets': await asyncio.to_thread(data_export.list_datasets)}


@router.post('/data-export/preview')
async def preview_export(request: Request, arguments: dict = Body(...)):
    from app.api.local import local_mutation
    local_mutation(request)
    try:
        res = await asyncio.to_thread(
            data_export.query_dataset,
            str(arguments.get('dataset') or ''),
            keyword=str(arguments.get('keyword') or ''),
            filters=arguments.get('filters') if isinstance(arguments.get('filters'), dict) else None,
            columns=arguments.get('columns') if isinstance(arguments.get('columns'), list) else None,
            sort_by=str(arguments.get('sort_by') or ''),
            sort_dir=str(arguments.get('sort_dir') or 'asc'),
            limit=int(arguments.get('limit') or data_export.DEFAULT_EXPORT_ROWS),
        )
        fmt = str(arguments.get('format') or 'csv').strip().lower()
        raw, mime, filename = data_export.serialize_export(res, fmt=fmt)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None
    return {
        'dataset': res['dataset'],
        'label': res['label'],
        'format': fmt,
        'mime': mime,
        'filename': filename,
        'size_bytes': len(raw),
        'total_matched': res['total_matched'],
        'exported_rows': res['exported_rows'],
        'truncated': res['truncated'],
        'columns': res['columns'],
        'preview_rows': res['rows'][: data_export.MAX_PREVIEW_ROWS],
    }


@router.post('/data-export/download')
async def download_export(request: Request, arguments: dict = Body(...)):
    from app.api.local import local_mutation
    local_mutation(request)
    try:
        res = await asyncio.to_thread(
            data_export.query_dataset,
            str(arguments.get('dataset') or ''),
            keyword=str(arguments.get('keyword') or ''),
            filters=arguments.get('filters') if isinstance(arguments.get('filters'), dict) else None,
            columns=arguments.get('columns') if isinstance(arguments.get('columns'), list) else None,
            sort_by=str(arguments.get('sort_by') or ''),
            sort_dir=str(arguments.get('sort_dir') or 'asc'),
            limit=int(arguments.get('limit') or data_export.DEFAULT_EXPORT_ROWS),
        )
        fmt = str(arguments.get('format') or 'csv').strip().lower()
        raw, mime, filename = data_export.serialize_export(res, fmt=fmt)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None
    return Response(
        content=raw,
        media_type=mime,
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'X-Export-Filename': filename,
            'X-Export-Rows': str(res['exported_rows']),
            'X-Export-Total': str(res['total_matched']),
            'Cache-Control': 'no-store',
        },
    )
