"""Explicit local editor API for the assistant's personality.md document."""
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, StrictBool, conint, constr
from app.assistant_personality.store import Conflict, MAX_BYTES, get_store
from .local import local_mutation

router = APIRouter(prefix='/assistant/personality', tags=['assistant-personality'],
                   dependencies=[Depends(local_mutation)])


class Confirmation(BaseModel):
    expected_revision: conint(strict=True, ge=0)
    confirmed: StrictBool

    class Config:
        extra = 'forbid'


class SaveRequest(Confirmation):
    content: constr(strict=True, min_length=1, max_length=MAX_BYTES)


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
