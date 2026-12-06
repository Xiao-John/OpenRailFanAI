"""Public zero-model train-code lookup."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from app.rail_code.lookup import lookup, status

router = APIRouter(prefix='/rail-code', tags=['rail-code'])


@router.get('/lookup')
async def lookup_code(q: str = Query(..., min_length=1, max_length=100), date: str | None = None):
    try:
        return await lookup(q, date)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get('/status')
async def lookup_status():
    return status()
