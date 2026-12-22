"""Local diagnostics & sanitized error log API."""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.api.local import local_mutation
from app.error_journal import clear_errors, list_errors

router = APIRouter(tags=["diagnostics"])


@router.get("/diagnostics/errors")
def get_error_logs(request: Request, limit: int = Query(default=30, ge=1, le=100)) -> dict:
    local_mutation(request)
    items = list_errors(limit=limit)
    return {"count": len(items), "errors": items}


@router.post("/diagnostics/errors/clear")
def clear_error_logs(request: Request) -> dict:
    local_mutation(request)
    cleared = clear_errors()
    return {"ok": True, "cleared": cleared}
