"""Read-only metadata for the developer-owned static prompt bundle."""
from fastapi import APIRouter, Depends
from app.prompts import manifest
from .local import local_mutation

router = APIRouter(prefix='/assistant', tags=['assistant-profile'], dependencies=[Depends(local_mutation)])


@router.get('/prompt-manifest')
def prompt_manifest():
    return manifest()
