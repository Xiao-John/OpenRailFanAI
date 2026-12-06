"""Zero-model capability streaming reuses chat lifecycle and disconnect cleanup."""
from fastapi import APIRouter, Body, HTTPException, Query, Request
from app.agent_v2 import tools
from app.models import ChatRequest
from .chat import chat_stream
from .local import local_mutation
from app.raillog.context import validate_session

router = APIRouter(tags=['workbench'])


@router.post('/capabilities/{name}/stream')
async def capability_stream(name: str, request: Request, arguments: dict = Body(...),
                            session_id: str | None = Query(None, min_length=1, max_length=128)):
    try:
        arguments = tools.validate(name, arguments)
        if name.startswith(('raillog_', 'memory_')):
            local_mutation(request)
            if name in {'raillog_propose_entry', 'memory_propose'}:
                session_id = validate_session(session_id)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None
    return await chat_stream(ChatRequest(
        message=tools.LABELS[name], session_id=session_id,
        memory_mode="local" if name.startswith("memory_") else "off",
        display_action={'tool': name, 'arguments': arguments},
        client_capabilities=['interaction_timing_v1']), request)
