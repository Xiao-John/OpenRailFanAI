"""Local-only presentation profile. Avatar bytes never enter a model request."""
import base64
import binascii
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, StrictBool, conint, constr
from app.assistant_profile.store import get_store, Conflict, MAX_AVATAR_BYTES
from app.assistant_profile.presets import PRESETS
from .local import local_mutation

router = APIRouter(prefix='/assistant', tags=['assistant-profile'], dependencies=[Depends(local_mutation)])


class Confirmation(BaseModel):
    expected_revision: conint(strict=True, ge=0)
    confirmed: StrictBool

    class Config:
        extra = 'forbid'


class RenameRequest(Confirmation):
    name: constr(strict=True, min_length=1, max_length=32)


class AvatarRequest(Confirmation):
    image_base64: constr(strict=True, min_length=1, max_length=((MAX_AVATAR_BYTES + 2)//3)*4) = Field(..., repr=False)
    mime: Literal['image/png', 'image/jpeg', 'image/webp']


class PresetRequest(Confirmation):
    preset_id: constr(strict=True, min_length=1, max_length=64)


def invoke(method, *args):
    try:
        return getattr(get_store(), method)(*args)
    except Conflict as error:
        raise HTTPException(409, detail=str(error)) from None
    except KeyError as error:
        raise HTTPException(404, detail=str(error)) from None
    except ValueError as error:
        raise HTTPException(422, detail=str(error)) from None


@router.get('')
def current(response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return invoke('get')


@router.patch('/name')
def rename(body: RenameRequest):
    return invoke('set_name', body.name, body.expected_revision, body.confirmed)


@router.put('/avatar')
def upload_avatar(body: AvatarRequest):
    try:
        content = base64.b64decode(body.image_base64, validate=True)
    except (ValueError, binascii.Error):
        raise HTTPException(422, detail='头像须使用有效的Base64编码') from None
    return invoke('set_avatar', content, body.mime, body.expected_revision, body.confirmed)


@router.get('/avatar/presets')
def avatar_presets():
    return {'presets': [dict(item) for item in PRESETS]}


@router.put('/avatar/preset')
def choose_preset(body: PresetRequest):
    return invoke('set_preset', body.preset_id, body.expected_revision, body.confirmed)


@router.get('/avatar')
def avatar(revision: int = Query(..., ge=0)):
    content, mime, etag = invoke('get_avatar', revision)
    return Response(content, media_type=mime, headers={'Cache-Control': 'no-store', 'ETag': etag,
                    'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "default-src 'none'; sandbox"})


@router.delete('/avatar')
def delete_avatar(body: Confirmation):
    return invoke('remove_avatar', body.expected_revision, body.confirmed)


@router.post('/reset')
def reset(body: Confirmation):
    return invoke('reset', body.expected_revision, body.confirmed)
