"""Local journal API; UI and Agent share the same proposal/confirmation service."""
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, StrictBool, constr
from app.raillog.store import get_store, Conflict
from .local import local_mutation

router = APIRouter(prefix='/raillog', tags=['raillog'], dependencies=[Depends(local_mutation)])


class StrictModel(BaseModel):
    class Config:
        extra = 'forbid'


class DraftRequest(StrictModel):
    session_id: constr(min_length=1, max_length=128)
    operation: str = 'create'
    entry_id: Optional[str] = None
    fields: Dict[str, Any] = Field(default_factory=dict)


class Confirmation(StrictModel):
    session_id: constr(min_length=1, max_length=128)
    confirmed: StrictBool
    edits: Dict[str, Any] = Field(default_factory=dict)


def invoke(method, *args, **kwargs):
    try:
        return getattr(get_store(), method)(*args, **kwargs)
    except KeyError as error:
        raise HTTPException(404, detail=str(error)) from None
    except Conflict as error:
        raise HTTPException(409, detail=str(error)) from None
    except ValueError as error:
        raise HTTPException(422, detail=str(error)) from None


@router.get('/query')
@router.get('/entries')
def query(collection: str = 'entries', filter_date: Optional[str] = None,
          filter_train: Optional[str] = None, filter_station: Optional[str] = None,
          filter_emu: Optional[str] = None, limit: int = 100, offset: int = 0):
    return invoke('query', collection, filter_date, filter_train, filter_station, filter_emu, limit, offset)


@router.get('/favorites')
def favorites(limit: int = 100, offset: int = 0):
    return invoke('query', 'favorites', limit=limit, offset=offset)


@router.get('/stats')
def stats(group_by: str = 'year'):
    return invoke('stats', group_by)


@router.post('/drafts')
def propose(body: DraftRequest):
    return invoke('propose', body.session_id, body.operation, body.entry_id, body.fields)


@router.post('/drafts/{draft_id}/confirm')
def confirm(draft_id: str, body: Confirmation):
    return invoke('confirm', body.session_id, draft_id, body.confirmed, body.edits)


@router.get('/export')
def export(format: str = 'json', collection: str = 'entries'):
    content = invoke('export', format, collection)
    return Response(content, media_type='application/json' if format == 'json' else 'text/csv',
                    headers={'Content-Disposition': f'attachment; filename="raillog.{format}"'})
