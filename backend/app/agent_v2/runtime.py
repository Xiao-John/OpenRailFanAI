"""One cancellable agent loop shared by HTTP and SSE consumers."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import time
from contextlib import suppress

from app.query_cache import scope_context
from app.error_journal import record_error
from app.metrics import record_request, record_stage
from httpx import TransportError

from app.agent_v2 import actions, card_curation, output, prompt, tools
from app.agent_v2.access import permitted, set_memory_enabled
from app.memory_v2 import context as memory
from app.assistant_profile import context as identity
from app.assistant_profile.store import default_profile
from app.assistant_personality import context as personality_context
from app.assistant_personality.store import default_snapshot
from app.agent_v2.protocol import ProtocolError, calls
from app.llm import client

MAX_STEPS = 6
TOTAL_TIMEOUT = 90
CONCURRENCY = 4
REALTIME = frozenset({"train_schedule", "ticket_query", "emu_routing", "station_screen", "rail_news"})


def _compact(value, limit=24000):
    def shrink(item, width, depth=0):
        if depth > 8:
            return "[嵌套内容已截断]"
        if isinstance(item, dict):
            return {str(k): shrink(v, width, depth + 1) for k, v in list(item.items())[:width]}
        if isinstance(item, list):
            return [shrink(v, width, depth + 1) for v in item[:width]]
        if isinstance(item, str):
            return item[:max(100, width * 40)]
        return item
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded) <= limit:
        return encoded
    for width in (20, 10, 5, 2, 1):
        result = {"observation": shrink(value, width), "truncated": True,
                  "note": "模型观察数据已截断，不能据此声称结果完整；界面保留工具卡片。"}
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(encoded) <= limit:
            return encoded
    return '{"truncated":true,"note":"结果过大，请缩小查询范围。"}'


def _fingerprint(call):
    def normalize(value):
        if isinstance(value, dict):
            return {k: normalize(v) for k, v in value.items()}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value.strip() if isinstance(value, str) else value
    return json.dumps([call["name"], normalize(call["arguments"])], ensure_ascii=False, sort_keys=True)


def _failure(summary):
    return {"status": "error", "summary": summary, "sources": [], "cards": [],
            "observation": {"status": "error", "error": summary}}


def _category(exc):
    current = exc
    for _ in range(6):
        if isinstance(current, (TimeoutError, ConnectionError, TransportError)):
            return "network"
        status = client._status_of(current)
        if status in {401, 403}:
            return "auth"
        if status:
            return "upstream"
        current = current.__cause__ or current.__context__
        if current is None:
            break
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "network"
    if isinstance(exc, ProtocolError):
        return "upstream"
    if isinstance(exc, ValueError):
        return "config"
    return "upstream" if isinstance(exc, client.LLMUnavailable) else "internal"


async def _batch(raw_calls, seen, steps, cards, sources, user_context, *, defer_cards=False):
    semaphore = asyncio.Semaphore(CONCURRENCY)
    pending = []

    async def invoke(index, call, duplicate, invalid):
        started = time.perf_counter()
        if invalid:
            result = _failure(invalid)
        elif duplicate:
            result = _failure("本次已执行相同参数查询，请使用已有结果或补充条件。")
        else:
            try:
                async with semaphore:
                    result = await tools.execute(call["name"], call["arguments"], user_context=user_context)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                entry = record_error(
                    exc,
                    source=f"tool:{call['name']}",
                    category="tool",
                    user_message="数据工具执行失败",
                    context={"tool": call["name"]},
                )
                result = _failure(f"数据工具执行失败（{entry['error_id']} · {entry['exc_type']}）")
                result["error_id"] = entry["error_id"]
        return index, call, result, round((time.perf_counter() - started) * 1000, 2)

    try:
        for call in raw_calls:
            invalid = None
            try:
                if not permitted(call["name"]):
                    raise ValueError("运转本仅允许本机应用访问。")
                call = dict(call, arguments=tools.validate(call["name"], call["arguments"]))
            except ValueError as exc:
                invalid = str(exc)
            identity = _fingerprint(call)
            duplicate = not invalid and identity in seen
            if not invalid:
                seen.add(identity)
            index = len(steps)
            call_id = f"tc_{index + 1}"
            step = {"call_id": call_id, "tool": call["name"],
                    "label": tools.LABELS.get(call["name"], "数据查询"), "status": "running", "summary": "", "duration_ms": 0,
                    "_started": time.perf_counter()}
            steps.append(step)
            yield {"type": "tool_call", **{k: step[k] for k in ("call_id", "tool", "label", "summary")}}
            pending.append(asyncio.create_task(invoke(index, call, duplicate, invalid)))
        for future in asyncio.as_completed(pending):
            index, call, result, duration = await future
            if '_session_revision' in result:
                memory.observed_sessions(result['_session_revision'], result['_session_refs'])
                yield {'type': 'memory_context', **memory.receipt()}
            if call['name'].startswith('memory_') and not await memory.still_current(result.get('observation', {}).get('records', [])):
                result = _failure('个人记忆已变更或过期，请重新查询。')
            if call['name'] == 'memory_search' and user_context is not None and result.get('status') == 'ok':
                memory.observed_records(result.get('observation', {}).get('records', []))
                yield {'type':'memory_context', **memory.receipt()}
            step = steps[index]
            step.pop("_started", None)
            step.update(status=result.get("status", "error"), summary=result.get("summary", ""), duration_ms=duration)
            step["sources"] = result.get("sources", [])
            for source in step["sources"]:
                if source not in sources:
                    sources.append(source)
            yield {"type": "tool_result", **deepcopy(step)}
            step_cards = []
            for card_index, original in enumerate(result.get("cards", [])):
                card = deepcopy(original)
                card["card_id"] = f"{step['call_id']}:{card_index}"
                card["schema_version"] = 2
                cards.append(card)
                step_cards.append(card)
                if not defer_cards:
                    yield {"type": "display_result", "card": deepcopy(card)}
            obs_payload = result.get("observation", result)
            if defer_cards and step_cards and isinstance(obs_payload, dict):
                obs_payload = {"_available_cards": card_curation.summarize_cards_for_observation(step_cards), **obs_payload}
            yield {"_evidence": result.get("observation", {}), "_observation": {"role": "tool", "tool_call_id": call["id"],
                                    "content": _compact(obs_payload)}}
    finally:
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def _produce(queue, message, history, llm, display_action, client_capabilities, ui_context=None):
    if display_action is None and ui_context is None:
        display_action = actions.news_command(message)
    client.set_active_provider(llm)
    client.reset_run_metrics()
    started = time.perf_counter()
    steps, cards, sources, thinking = [], [], [], []
    seen = set()
    executed_calls = []
    observations = []
    output_degraded = repeated = False
    answer = ""
    error = error_category = error_id = error_type = None
    usage_available = True
    direct = display_action is not None
    cards_emitted = direct
    assistant = default_profile()
    personality = default_snapshot()
    history = [{"role": m["role"], "content": m.get("content", "")} for m in (history or [])[-12:]
               if m.get("role") in {"user", "assistant"}]
    user_context = "\n".join([m["content"] for m in history if m["role"] == "user"] + [message])
    from app.ui_context import context_message
    page = context_message(ui_context)
    messages = [] if direct else [{"role": "system", "content": ""}, *history]
    if page:
        messages.append({"role": "user", "content": page})
        user_context += "\n" + page
    messages.append({"role": "user", "content": message})
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT):
            assistant = await identity.snapshot()
            personality = await personality_context.snapshot()
            if 'assistant_personality_v1' in (client_capabilities or []):
                await queue.put({'type':'assistant_personality','personality':{k:personality[k] for k in ('revision','sha256','is_default')}})
            if "assistant_profile_v1" in (client_capabilities or []):
                await queue.put({"type":"assistant_profile", "profile":assistant})
            selected = await memory.prepare(include_records=not direct)
            set_memory_enabled(bool(selected and selected['enabled']), bool(selected and selected.get('cross_session_enabled')))
            if not direct:
                sys_prompt = prompt.build(assistant, personality)
                from app.data import rail_lore as _rail_lore
                recent_user_text = "\n".join(
                    [m["content"] for m in history[-4:] if m["role"] == "user"] + [message]
                )
                lore_hits = _rail_lore.match_context(recent_user_text, max_items=5, skip_core=True)
                if lore_hits:
                    sys_prompt += "\n\n" + _rail_lore.format_auto_rag_hint(lore_hits)
                messages[0]['content'] = sys_prompt
            if selected is not None:
                await queue.put({'type':'memory_context', **memory.receipt()})
            for round_index in range(MAX_STEPS):
                if direct:
                    normalized = actions.resolve(display_action)
                    turn = {"tool_calls": calls([dict(c, id=f"action_{i}") for i, c in enumerate(normalized)]), "answer": ""}
                else:
                    if not await memory.still_current():
                        raise ProtocolError("个人记忆已变更，请重新提问以使用最新内容。")
                    turn = None
                    pending_thinking = []
                    if "interaction_timing_v1" in (client_capabilities or []):
                        await queue.put({"type": "stage", "phase": "planning" if round_index == 0 else "interpreting",
                                         "stage": "分析请求" if round_index == 0 else "整理结果",
                                         "ms": round((time.perf_counter() - started) * 1000, 2),
                                         "label": "正在分析请求" if round_index == 0 else "正在整理查询结果"})
                    stream = client.stream_agent_turn(messages, [s for s in tools.schemas() if permitted(s["function"]["name"])], thinking_enabled=(llm or {}).get("thinking_enabled") is True)
                    try:
                        async for event in stream:
                            if event["type"] == "thinking":
                                if selected is not None:
                                    pending_thinking.append(event)
                                else:
                                    thinking.append(event["delta"])
                                    await queue.put(event)
                            elif event["type"] == "turn":
                                turn = event
                    finally:
                        await stream.aclose()
                    if not await memory.still_current():
                        raise ProtocolError("个人记忆已变更，本次旧记忆结果已停止发布，请重新提问。")
                    for thought in pending_thinking:
                        thinking.append(thought['delta'])
                        await queue.put(thought)
                    if turn is None:
                        raise ProtocolError("模型没有返回完整回复。")
                    usage_available = usage_available and turn.get("usage_available", False)
                raw_calls = calls(turn.get("tool_calls", []))
                executed_calls.extend(raw_calls)
                if not raw_calls:
                    answer = turn.get("answer", "")
                    if not answer:
                        raise ProtocolError("模型没有返回回答或工具调用。")
                    blocks = card_curation.compose(
                        answer, cards,
                        allow_comparison="train_comparison_v1" in (client_capabilities or ()),
                    )
                    if not any(isinstance(b, dict) or b.strip() for b in blocks):
                        raise ProtocolError("模型未返回可展示的内容。")
                    evidence, cards = cards, []
                    answer = ""
                    offset = 0
                    repeated = turn.get("repeated", False)
                    for block in blocks:
                        if isinstance(block, dict):
                            # Android and JavaScript both index strings in UTF-16.
                            block["answer_offset_utf16"] = offset
                            cards.append(block)
                            await queue.put({"type": "display_result", "card": deepcopy(block)})
                        else:
                            publication = output.publish(block, evidence, observations)
                            text = publication["answer"]
                            output_degraded |= publication["degraded"]
                            repeated |= publication["repeated"]
                            await queue.put({"type": "answer", "delta": text})
                            answer += text
                            offset += len(text.encode("utf-16-le")) // 2
                    cards_emitted = True
                    for obs in observations:
                        for receipt in obs.get("results", []):
                            if isinstance(receipt, dict) and receipt.get("tool") == "train.delay_history":
                                archive = receipt.get("text") or receipt.get("error")
                                if archive and archive not in answer:
                                    answer += "\n\n" + archive
                                    await queue.put({"type": "answer", "delta": "\n\n" + archive})
                    break
                assistant_message = {"role": "assistant", "content": "", "tool_calls": [
                    {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}} for c in raw_calls]}
                if turn.get("_reasoning_content") or turn.get("thinking"):
                    assistant_message["reasoning_content"] = turn.get("_reasoning_content") or turn["thinking"]
                if turn.get("_responses_reasoning"):
                    assistant_message["_responses_reasoning"] = turn["_responses_reasoning"]
                messages.append(assistant_message)
                batch = _batch(raw_calls, seen, steps, cards, sources, None if direct else user_context, defer_cards=not direct)
                try:
                    async for event in batch:
                        if "_observation" in event:
                            messages.append(event["_observation"])
                            observations.append(event["_evidence"])
                        else:
                            await queue.put(event)
                finally:
                    await batch.aclose()
                if direct:
                    answer = "\n".join(step["summary"] for step in steps if step["summary"])
                    if len(cards) == 1 and cards[0].get("kind") == "rail_news":
                        answer = cards[0].get("message") or answer
                    if "rail_news_v1" not in (client_capabilities or []):
                        for card in cards:
                            if card.get("kind") == "rail_news":
                                answer += "".join(
                                    f"\n- {item['published_at']} · {item['source']} · {item['title']} [原文]({item['url']})"
                                    for item in card.get("items", [])
                                )
                    if answer:
                        await queue.put({"type": "answer", "delta": answer})
                    break
            else:
                raise ProtocolError("已达到本次查询步骤上限，请根据已有结果缩小问题范围。")
    except asyncio.CancelledError:
        record_request("cancelled")
        record_stage("pipeline", (time.perf_counter() - started) * 1000)
        raise
    except Exception as exc:
        if memory.receipt().get('stale'):
            thinking.clear()
            cards[:] = [c for c in cards if not c.get('kind', '').startswith('memory_')]
            await queue.put({'type':'memory_context', **memory.receipt()})
        if not cards_emitted:
            # Keep factual receipts on interruption, never publish raw recommendations.
            cards[:] = [c for c in cards if c.get("kind") != "photo_spots"]
        if not cards_emitted and cards:
            for card in cards:
                await queue.put({"type": "display_result", "card": deepcopy(card)})
            cards_emitted = True
        error_category = _category(exc)
        error = str(exc) if isinstance(exc, ProtocolError) else {
            "auth": "模型服务认证失败，请检查服务商设置。", "network": "本次请求超时或连接中断，请重试。",
            "config": "请求或模型配置无效，请检查参数。", "upstream": "模型服务暂时不可用，请稍后重试。",
            "internal": "本次处理未能完成，请重试。"}[error_category]
        err_entry = record_error(
            exc,
            source="agent_runtime",
            category=error_category,
            user_message=error,
            context={"steps_done": len(steps), "cards_count": len(cards)},
        )
        error_id = err_entry["error_id"]
        error_type = err_entry["exc_type"]
        for step in steps:
            if step["status"] == "running":
                step.update(status="error", summary="本次查询已中断。", sources=[],
                            duration_ms=round((time.perf_counter() - step.pop("_started")) * 1000, 2))
                await queue.put({"type": "tool_result", **deepcopy(step)})
        await queue.put({
            "type": "error",
            "message": error,
            "category": error_category,
            "error_id": error_id,
            "error_type": error_type,
        })
        answer = ("已保留取得的查询结果。" if cards else "") + error
        await queue.put({"type": "replace", "text": answer})
    used = {s["tool"] for s in steps}
    policy = "mixed" if used & REALTIME and "web_search" in used else "realtime" if used & REALTIME else "knowledge"
    intent = "agent_v2"
    slots = []
    if len(used) == 1:
        intent = {"train_schedule": "schedule", "ticket_query": "ticket", "emu_routing": "emu_routing",
                  "photo_spot_search": "photo_spot", "rail_route_mileage": "rail_line",
                  "station_lookup": "station", "station_screen": "station", "rail_news": "news",
                  "web_search": "news"}.get(next(iter(used)), "agent_v2")
    if intent == "photo_spot":
        args = next(c["arguments"] for c in executed_calls if c["name"] == "photo_spot_search")
        scope = args.get("station") or args.get("location") or args.get("scope")
        if scope:
            slots = [{"name": "location", "value": scope}]
    record_request("completed" if error is None or cards else "failed", degraded=error is not None or output_degraded,
                   tool_failed=any(step["status"] == "error" for step in steps), truncated=client.was_truncated() or repeated)
    record_stage("pipeline", (time.perf_counter() - started) * 1000)
    metrics = client.get_run_metrics()
    if error is None and not direct:
        try:
            await memory.finish_turn(llm)
        except Exception:
            pass  # Optional extraction cannot replace a completed answer.
    await queue.put({"type": "done", "assistant": assistant, "personality": {k:personality[k] for k in ("revision","sha256","is_default")}, "memory_context": memory.receipt(), "answer": answer, "thinking": "".join(thinking), "answer_policy": policy,
                     "tool_steps": steps, "display_results": cards, "sources": sources,
                     "usage": {k: metrics.get(k, 0) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
                     "usage_available": usage_available and error is None,
                     "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                     "error": error, "error_category": error_category,
                     "error_id": error_id, "error_type": error_type,
                     "intent": intent, "slots": slots, "question_type": policy,
                     "process_logs": [s["label"] + "：" + s["summary"] for s in steps],
                     "truncated": client.was_truncated() or repeated, "truncate_reason": "repetition" if repeated else "length" if client.was_truncated() else None,
                     "degraded": error is not None or output_degraded,
                     "output_guard": "structured_fact_projection" if output_degraded else None, "planner": "agent_v2"})
    await queue.put(None)


async def run_stream(message, history=None, llm=None, display_action=None, client_capabilities=None, ui_context=None, session_id=None):
    """Each producer owns request-local ContextVars and every spawned operation."""
    started = time.perf_counter()
    timings = {}
    queue = asyncio.Queue(maxsize=32)
    async def scoped_producer():
        from app.raillog.context import session_context
        with scope_context(), tools.execution_scope(), session_context(session_id):
            await _produce(queue, message, history, llm, display_action, client_capabilities, ui_context)
    task = asyncio.create_task(scoped_producer())
    try:
        if "interaction_timing_v1" in (client_capabilities or []):
            timings["accepted_ms"] = round((time.perf_counter() - started) * 1000, 2)
            yield {"type": "stage", "phase": "accepted", "stage": "接收请求", "label": "请求已接收", "ms": timings["accepted_ms"]}
        while True:
            # If an unexpected initialization error occurs, do not wait forever.
            waiter = asyncio.create_task(queue.get())
            try:
                await asyncio.wait({waiter, task}, return_when=asyncio.FIRST_COMPLETED)
                if waiter.done():
                    event = waiter.result()
                elif task.done() and queue.empty():
                    await task
                    break
                else:
                    event = await waiter
            finally:
                if not waiter.done():
                    waiter.cancel()
                    with suppress(asyncio.CancelledError):
                        await waiter
            if event is None:
                break
            key = {"tool_call": "first_tool_ms", "display_result": "first_card_ms",
                   "answer": "first_answer_ms"}.get(event.get("type"))
            if key and key not in timings:
                timings[key] = round((time.perf_counter() - started) * 1000, 2)
                record_stage("interaction." + key, timings[key])
            if event.get("type") == "done":
                timings["total_ms"] = round((time.perf_counter() - started) * 1000, 2)
                event = {**event, "timings": dict(timings)}
            yield event
        await task
    finally:
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def run(message, history=None, llm=None, display_action=None, client_capabilities=None, ui_context=None, session_id=None):
    stream = run_stream(message, history, llm, display_action, client_capabilities, ui_context, session_id)
    result = None
    try:
        async for event in stream:
            if event.get("type") == "done":
                result = {k: v for k, v in event.items() if k != "type"}
    finally:
        await stream.aclose()
    if result is None:
        raise RuntimeError("Agent ended without a final result")
    return result
