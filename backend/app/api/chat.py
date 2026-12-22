"""HTTP adapters for the shared chat event runtime."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
import os
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.agent_v2.access import local_capabilities
from app.api.local import local_mutation
from app.error_journal import record_error
from app.models import ChatRequest
from app.memory_v2.context import memory_request
from app.assistant_profile.context import profile_scope
from app.assistant_profile.store import default_profile
from app.assistant_personality.context import personality_scope
from app.assistant_personality.store import default_snapshot

_log = logging.getLogger("railfan.api")
router = APIRouter(tags=["chat"])


def _runtime():
    # LM migration remains explicit; Main does not import the legacy pipeline.
    if os.environ.get("APP_VARIANT", "main").lower() == "lm":
        from app.pipeline import orchestrator
        return orchestrator
    from app.agent_v2 import runtime
    return runtime


def _arguments(req: ChatRequest) -> dict:
    values = dict(history=[m.dict() for m in req.history], llm=req.llm_spec(),
                  display_action=req.display_action, client_capabilities=req.client_capabilities)
    if os.environ.get("APP_VARIANT", "main").lower() != "lm":
        values.update(ui_context=req.ui_context.dict() if req.ui_context else None, session_id=req.session_id)
    return values


def _safe_label(value: str | None, *, max_len: int = 32) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "", value or "")[:max_len] or "-"


def _local_access(request):
    if request is None or getattr(request, "client", None) is None:
        return False
    try:
        local_mutation(request)
    except HTTPException:
        return False
    return True


def _memory_scope(req, request, source_guard=None):
    if req.memory_mode == "off":
        return memory_request(None)
    if os.environ.get("APP_VARIANT", "main").lower() == "lm":
        raise HTTPException(422, "此版本未提供本机记忆服务")
    if not _local_access(request):
        raise HTTPException(403, "本机记忆仅允许本机同源请求")
    return memory_request(req.message, req.session_id, req.memory_exclude_ids, req.memory_source_id, source_guard)


async def _capture_memory_guard(req, request):
    _memory_scope(req, request)  # Authorization precedes any local store access.
    if req.memory_mode == 'off' or not req.session_id:
        return None
    def read():
        from app.memory_v2.store import get_store
        from app.memory_v2.advanced_store import digest
        return get_store().source_guard(req.session_id, req.memory_source_id or digest(req.session_id + '\n' + req.message))
    try:
        return await asyncio.to_thread(read)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None


@router.post("/chat", response_model=None)
async def chat(req: ChatRequest, request: Request = None) -> dict:
    """Collect the same runtime used by SSE, retaining the complete done contract."""
    _log.info("chat(block) session=%s", _safe_label(req.session_id))
    source_guard = await _capture_memory_guard(req, request)
    with _memory_scope(req, request, source_guard), local_capabilities(_local_access(request)), profile_scope(_local_access(request)), personality_scope(_local_access(request)):
        result = await _runtime().run(req.message, **_arguments(req))
    return result.dict() if hasattr(result, "dict") else result


def _sse_encode(event: dict) -> str:
    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


@router.post("/chat/stream")
async def chat_stream(req: ChatRequest, request: Request) -> StreamingResponse:
    _log.info("chat(stream) session=%s", _safe_label(req.session_id))
    source_guard = await _capture_memory_guard(req, request)

    async def gen():
        identity_state = {}
        personality_state = {}
        owner = asyncio.current_task()
        disconnected = False
        completed = False
        snapshot = {"answer": "", "thinking": "", "display_results": [], "tool_steps": [],
                    "sources": [], "usage": {}, "usage_available": False, "latency_ms": 0, "answer_policy": "knowledge"}

        closing = False

        async def watch_disconnect():
            nonlocal disconnected
            while True:
                lost = await request.is_disconnected()
                # Starlette's nonblocking poll uses its own cancellation scope.
                # If it also consumes watcher.cancel(), never start another poll.
                if closing:
                    return
                if lost:
                    disconnected = True
                    owner.cancel()
                    return
                await asyncio.sleep(0.025)

        stream = _runtime().run_stream(req.message, **_arguments(req))
        watcher = asyncio.create_task(watch_disconnect())
        try:
            while True:
                try:
                    # Context is copied into the runtime's request task on first iteration.
                    with _memory_scope(req, request, source_guard), local_capabilities(_local_access(request)), profile_scope(_local_access(request), identity_state), personality_scope(_local_access(request), personality_state):
                        event = await stream.__anext__()
                except StopAsyncIteration:
                    break
                kind = event.get("type")
                if kind == "assistant_profile":
                    snapshot["assistant"] = event["profile"]
                elif kind == "assistant_personality":
                    snapshot["personality"] = event["personality"]
                elif kind in {"answer", "thinking", "think"}:
                    key = "answer" if kind == "answer" else "thinking"
                    snapshot[key] += str(event.get("delta") or "")
                elif kind == "replace":
                    snapshot["answer"] = str(event.get("text") or "")
                elif kind == "display_result" and isinstance(event.get("card"), dict):
                    snapshot["display_results"].append(event["card"])
                elif kind in {"tool_call", "tool_result"}:
                    step = {k: v for k, v in event.items() if k != "type"}
                    if kind == "tool_call":
                        step["status"] = "running"
                    previous = next((s for s in snapshot["tool_steps"] if s.get("call_id") == step.get("call_id")), None)
                    if previous is None:
                        snapshot["tool_steps"].append(step)
                    else:
                        previous.update(step)
                    snapshot["sources"] = list(dict.fromkeys([*snapshot["sources"], *event.get("sources", [])]))
                yield _sse_encode(event)
                if kind == "done":
                    completed = True
                    break
            if not completed and not disconnected:
                message = "生成提前结束；已取得的结果已保留。"
                yield _sse_encode({"type": "error", "message": message, "category": "internal"})
                yield _sse_encode({"type": "done", **snapshot, "assistant": identity_state.get("profile", default_profile()), "personality": {k:personality_state.get("personality", default_snapshot())[k] for k in ("revision","sha256","is_default")}, "error": message, "error_category": "internal"})
        except asyncio.CancelledError:
            if not disconnected:
                raise
        except Exception as exc:
            err_entry = record_error(
                exc,
                source="chat_stream",
                category="internal",
                user_message="生成暂时不可用；已取得的结果已保留。",
                context={"session_id": _safe_label(req.session_id)},
            )
            if not completed and not disconnected:
                message = f"生成暂时不可用（{err_entry['error_id']}）；已取得的结果已保留。"
                yield _sse_encode({
                    "type": "error",
                    "message": message,
                    "category": "internal",
                    "error_id": err_entry["error_id"],
                    "error_type": err_entry["exc_type"],
                    "detail": err_entry["detail"],
                })
                yield _sse_encode({
                    "type": "done",
                    **snapshot,
                    "assistant": identity_state.get("profile", default_profile()),
                    "personality": {k: personality_state.get("personality", default_snapshot())[k] for k in ("revision", "sha256", "is_default")},
                    "error": message,
                    "error_category": "internal",
                    "error_id": err_entry["error_id"],
                    "error_type": err_entry["exc_type"],
                    "error_detail": err_entry["detail"],
                })
        finally:
            closing = True
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
            await stream.aclose()

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive",
    })


@router.get("/sessions")
async def sessions_info() -> dict:
    capabilities = []
    if os.environ.get("APP_VARIANT", "main").lower() != "lm":
        capabilities = ["ticket_fare_availability_v1", "agent_v2", "rail_code_lookup_v1", "display_schema_v2", "ui_context_v1", "station_screen_v2", "rail_route_v2", "rail_news_v1", "raillog_v1", "ocr_extract_v1", "spotting_window_v1", "transfer_plan_v1", "interaction_timing_v1", "capability_stream_v1", "personal_memory_v2", "advanced_memory_v1", "cross_session_memory_v1", "assistant_profile_v1", "assistant_personality_v1", "prompt_bundle_v1"]
    return {**({"supported_client_capabilities": capabilities} if capabilities else {}), "multi_turn": True,
            "cancellable": True, "max_history_turns": 6, "auth_required": False, "billing_enabled": False}
