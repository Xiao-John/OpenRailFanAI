"""Public zero-model train-code lookup (offline snapshot + live 12306 trainPrefix)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from app.rail_code.live_12306 import LIVE_PROVIDER
from app.rail_code.lookup import lookup, status

router = APIRouter(prefix='/rail-code', tags=['rail-code'])


@router.get('/lookup')
async def lookup_code(
    q: str = Query(..., min_length=1, max_length=100),
    date: str | None = None,
    live: bool = False,
):
    try:
        return await lookup(q, date, live=live)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get('/live/lookup')
async def live_lookup_code(
    q: str = Query(..., min_length=1, max_length=100),
    date: str | None = None,
):
    try:
        return await lookup(q, date, live=True)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.post('/sync')
async def sync_live_train_prefix():
    """Fetch the latest 12306 trainPrefix.html?tab=t2 table and persist into dict.db."""
    try:
        return await LIVE_PROVIDER.sync_to_dictionary()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f'同步 12306 官方车次对照表失败：{exc}') from None


@router.get('/status')
async def lookup_status():
    return status()
