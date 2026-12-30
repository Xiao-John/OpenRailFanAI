"""Native streamed function calls using the existing provider transport and pool."""
from __future__ import annotations

import asyncio
from collections import OrderedDict

from app.agent_v2.protocol import (ProtocolError, TurnBuffer, chat_messages, field,
                                   fallback_messages, json_turn, responses_messages)
from app.llm import client as transport
from app.repetition import detect, cut

_TOOL_SUPPORT: OrderedDict[tuple, bool] = OrderedDict()


def unsupported_tools(exc: Exception) -> bool:
    if transport._status_of(exc) not in {400, 422}:
        return False
    text = transport._raw_message(exc).lower()
    return (any(term in text for term in ("tools", "tool_choice", "function calling", "function_call"))
            and any(term in text for term in ("not supported", "unsupported", "unknown parameter", "unrecognized", "does not support", "not allowed")))


def _support_key(provider, dialect):
    return provider.base_url.rstrip("/"), provider.model, dialect


def _remember(key, supported):
    _TOOL_SUPPORT[key] = supported
    _TOOL_SUPPORT.move_to_end(key)
    while len(_TOOL_SUPPORT) > 128:
        _TOOL_SUPPORT.popitem(last=False)


async def stream_agent_turn(messages, tools, thinking_enabled=False):
    """Yield real thinking deltas, then one complete normalized turn.

    Body text is held until call assembly finishes. Unsupported native tools use
    the same transport with an explicit JSON protocol and a bounded capability cache.
    """
    if transport.get_settings().llm_mock:
        yield {"type": "turn", "tool_calls": [], "answer": "演示模式：请配置模型服务商以使用铁路工具查询。",
               "thinking": "", "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
               "usage_available": True, "mock": True}
        return
    provider = transport.current_provider()
    client = await transport._get_async_client(provider)
    ladder = transport._Ladder(provider)
    stream = None
    while True:
        ladder.attempts += 1
        key = _support_key(provider, ladder.dialect)
        native = _TOOL_SUPPORT.get(key, True) and provider.supports_tools is not False
        request_messages = chat_messages(messages) if native else fallback_messages(messages, tools)
        kw = transport._kwargs_for(
            ladder.dialect, provider, messages=request_messages, model=provider.model,
            temperature=0.3, max_tokens=transport.effective_max_tokens(request_messages),
            json_mode=not native, no_think=not thinking_enabled, dropped=ladder.dropped, stream=True)
        if ladder.dialect == "responses":
            kw["input"] = responses_messages(messages if native else request_messages)
        if native:
            # Responses may otherwise require every property, including both
            # sides of mutually exclusive options such as train and trains.
            kw["tools"] = tools if ladder.dialect == "chat_completions" else [
                {"type": "function", "strict": False, **tool["function"]} for tool in tools]
        try:
            stream = await transport._create_stream(client, ladder, kw)
            iterator = stream.__aiter__()
            first = await iterator.__anext__()
            break
        except (asyncio.CancelledError, GeneratorExit):
            if stream is not None:
                await transport._aclose_stream(stream)
            raise
        except Exception as exc:
            if stream is not None:
                await transport._aclose_stream(stream)
                stream = None
            if native and unsupported_tools(exc) and not ladder.exhausted:
                _remember(key, False)
                continue
            if ladder.advance(exc) is not None:
                continue
            raise transport.LLMUnavailable(transport._err_diagnostic(exc, provider=provider, dialect=ladder.dialect)) from None

    buffer = TurnBuffer()
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    usage_available = finished = repeated = False
    previous = (0, 0, 0)
    try:
        pending = first
        while True:
            chunk, pending = pending, None
            if chunk is None:
                try:
                    chunk = await iterator.__anext__()
                except StopAsyncIteration:
                    break
            observed = transport._stream_usage(chunk, ladder.dialect)
            if observed is not None:
                usage_available = True
                current = transport._usage_tuple(observed, ladder.dialect)
                metrics = transport._metrics_ref()
                for i, key in enumerate(usage):
                    metrics[key] += max(current[i] - previous[i], 0)
                    usage[key] = current[i]
                previous = current
                call = transport._CALL.get()
                if call is not None:
                    call.prompt_tokens, call.completion_tokens = current[:2]
            if ladder.dialect == "chat_completions":
                reason = transport._chat_finish_reason(chunk)
                finished = finished or bool(reason)
                if reason == "length":
                    transport.mark_truncated()
            else:
                kind = field(chunk, "type", "")
                if kind in {"response.failed", "response.error", "error"}:
                    raise transport.LLMUnavailable("模型服务返回失败；已保留取得的数据。")
                if kind in {"response.completed", "response.incomplete"}:
                    finished = True
                if kind == "response.incomplete" or transport._responses_incomplete(field(chunk, "response")):
                    transport.mark_truncated()
            for delta in buffer.consume(chunk, ladder.dialect):
                if thinking_enabled and delta:
                    yield {"type": "thinking", "delta": delta}
            if native and not buffer.items and detect(buffer.text) is not None:
                buffer.text, repeated = cut(buffer.text)
                finished = True
                break
        if not finished:
            raise ProtocolError("模型流在完成标记前结束，请重试。")
        result = buffer.finish() if native else json_turn(buffer.text)
        if native and result["tool_calls"] and transport.was_truncated():
            raise ProtocolError("模型工具参数因输出长度限制而截断，未执行。")
        result.update(type="turn", usage=usage, usage_available=usage_available,
                      thinking=buffer.thinking if thinking_enabled else "", repeated=repeated,
                      _reasoning_content=buffer.thinking if native else "")
        yield result
    except (asyncio.CancelledError, GeneratorExit, ProtocolError, transport.LLMUnavailable):
        raise
    except Exception as exc:
        raise transport.LLMUnavailable(transport._err_diagnostic(exc, provider=provider, dialect=ladder.dialect)) from None
    finally:
        await transport._aclose_stream(stream)
