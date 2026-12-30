"""Offline provider-wire fixtures for the shared tool protocol."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch, AsyncMock

from app.agent_v2.protocol import TurnBuffer, ProtocolError, json_turn, responses_messages, fallback_messages
from app.llm import agent, client
from app.llm.providers import Provider, provider_from_dict


def chunk(delta=None, finish=None, usage=None):
    return NS(choices=[NS(delta=NS(**(delta or {})), finish_reason=finish)], usage=usage)


class Stream:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.closed = False
    def __aiter__(self):
        return self
    async def __anext__(self):
        try:
            return next(self.chunks)
        except StopIteration:
            raise StopAsyncIteration
    async def close(self):
        self.closed = True


class ProtocolTests(unittest.TestCase):
    def test_native_fragments_and_multiple_calls(self):
        buffer = TurnBuffer()
        buffer.consume(chunk({"content": "未核实的前置说明", "tool_calls": [NS(index=0, id="abc", function=NS(name="train_", arguments='{"train":'))]}), "chat_completions")
        buffer.consume(chunk({"tool_calls": [NS(index=0, id=None, function=NS(name="schedule", arguments='"G1"}')), NS(index=1, id="def", function=NS(name="station_lookup", arguments='{"name":"北京"}'))]}), "chat_completions")
        result = buffer.finish()
        self.assertEqual(result["tool_calls"][0], {"id": "abc", "name": "train_schedule", "arguments": {"train": "G1"}})
        self.assertEqual(len(result["tool_calls"]), 2)

    def test_responses_fragments_and_output_mapping(self):
        buffer = TurnBuffer()
        for event in [
            {"type":"response.output_item.added", "output_index":1, "item":{"type":"function_call", "call_id":"c1", "name":"train_schedule", "arguments":""}},
            {"type":"response.function_call_arguments.delta", "output_index":1, "delta":'{"train":"G1"}'},
            {"type":"response.output_item.done", "output_index":1, "item":{"type":"function_call", "call_id":"c1", "name":"train_schedule", "arguments":'{"train":"G1"}'}}]:
            buffer.consume(event, "responses")
        self.assertEqual(buffer.finish()["tool_calls"][0]["arguments"], {"train":"G1"})
        self.assertEqual(responses_messages([{"role":"tool","tool_call_id":"c1","content":"data"}]),
                         [{"type":"function_call_output","call_id":"c1","output":"data"}])

    def test_invalid_call_never_becomes_executable(self):
        for text in ['{"tool_calls":[{"name":"x","arguments":[]}]}', '{"tool_calls":[],"answer":3}', '{"tool_calls":[],"arbitrary":"x"}']:
            with self.assertRaises(ProtocolError):
                json_turn(text)
        buffer = TurnBuffer()
        buffer.consume(chunk({"tool_calls":[NS(index=0,id="x",function=NS(name="x",arguments='{'))]}), "chat_completions")
        with self.assertRaises(ProtocolError):
            buffer.finish()

    def test_fallback_preserves_original_system_discipline(self):
        messages = fallback_messages([{"role":"system","content":"事实必须有依据"}, {"role":"user","content":"question"}], [])
        self.assertEqual(sum(m["role"] == "system" for m in messages), 1)
        self.assertIn("事实必须有依据", messages[0]["content"])

    def test_support_declaration_is_real_provider_config(self):
        provider = provider_from_dict("gateway", {"base_url":"https://example.com", "supports_tools":False}, source="file")
        self.assertFalse(provider.supports_tools)
        self.assertFalse(provider.public()["supports_tools"])
        self.assertNotIn("supports_tools", provider.extra_body)
        with self.assertRaises(ValueError):
            provider_from_dict("gateway", {"base_url":"https://example.com", "supports_tools":"false"}, source="file")

    def test_support_detection_is_specific(self):
        for code, text, wanted in [(400,"tools is not supported",True), (400,"invalid model",False), (401,"tools not supported",False), (429,"tools not supported",False), (422,"unknown parameter: tools",True)]:
            error = RuntimeError(text); error.status_code = code
            self.assertEqual(agent.unsupported_tools(error), wanted)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        agent._TOOL_SUPPORT.clear()
        client.reset_run_metrics()
        self.provider = Provider(id="test", label="Test", base_url="https://example.com/v1", model="model", api="chat_completions")

    async def collect(self, streams):
        async def create(*args):
            item = streams.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        with patch.object(client, "get_settings", return_value=NS(llm_mock=False)), patch.object(client, "current_provider", return_value=self.provider), patch.object(client,"_get_async_client",AsyncMock(return_value=object())), patch.object(client,"_create_stream", side_effect=create), patch.object(client,"effective_max_tokens",return_value=1000), patch.object(client,"_kwargs_for",return_value={}):
            return [event async for event in agent.stream_agent_turn([{"role":"user","content":"hi"}], [])]

    async def test_body_is_buffered_usage_counted_once_and_stream_closed(self):
        usage = NS(prompt_tokens=12, completion_tokens=5, total_tokens=17)
        stream = Stream([chunk({"content":"hello"}), chunk(finish="stop",usage=usage), chunk(usage=usage)])
        result = await self.collect([stream])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["answer"], "hello")
        self.assertEqual(client.get_run_metrics()["total_tokens"],17)
        self.assertTrue(stream.closed)

    async def test_specific_unsupported_uses_json_fallback(self):
        error = RuntimeError("tools is not supported"); error.status_code = 400
        stream = Stream([chunk({"content":'{"tool_calls":[],"answer":"hello"}'},finish="stop")])
        result = await self.collect([error,stream])
        self.assertEqual(result[0]["answer"], "hello")
        self.assertFalse(next(iter(agent._TOOL_SUPPORT.values())))

    async def test_responses_wire_preserves_reasoning_and_call_output(self):
        from dataclasses import replace
        self.provider = replace(self.provider, api="responses")
        reasoning = {"type":"reasoning", "id":"reason1", "summary":[], "encrypted_content":"opaque"}
        messages = [{"role":"system","content":"system"},
                    {"role":"assistant","content":"", "_responses_reasoning":[reasoning],
                     "tool_calls":[{"id":"call1","type":"function","function":{"name":"train_schedule","arguments":'{"train":"G1"}'}}]},
                    {"role":"tool","tool_call_id":"call1","content":"observed"}]
        stream = Stream([NS(type="response.output_text.delta",delta="done"),
                         NS(type="response.completed",response=NS(status="completed",usage=NS(input_tokens=5,output_tokens=2,total_tokens=7)))])
        captured = []
        async def create(client_arg, ladder, kwargs):
            captured.append(kwargs)
            return stream
        with patch.object(client,"get_settings",return_value=NS(llm_mock=False)),patch.object(client,"current_provider",return_value=self.provider),patch.object(client,"_get_async_client",AsyncMock(return_value=object())),patch.object(client,"_create_stream",side_effect=create),patch.object(client,"effective_max_tokens",return_value=1000),patch.object(client,"_kwargs_for",return_value={}):
            from app.agent_v2.tools import schemas
            schedule = next(t for t in schemas() if t['function']['name'] == 'train_schedule')
            events = [e async for e in agent.stream_agent_turn(messages,[schedule])]
        self.assertIs(captured[0]['tools'][0]['strict'], False)
        self.assertEqual(captured[0]['tools'][0]['parameters']['required'], [])
        self.assertEqual(captured[0]["input"][0], reasoning)
        self.assertEqual(captured[0]["input"][2], {"type":"function_call_output","call_id":"call1","output":"observed"})
        self.assertEqual(events[-1]["answer"], "done")
        self.assertEqual(events[-1]["usage"]["total_tokens"], 7)

    async def test_incomplete_responses_keeps_actual_usage_and_text(self):
        from dataclasses import replace
        self.provider = replace(self.provider, api="responses")
        stream = Stream([NS(type="response.output_text.delta",delta="部分内容"),
                         NS(type="response.incomplete",response=NS(status="incomplete",usage=NS(input_tokens=7,output_tokens=3,total_tokens=10)))])
        events = await self.collect([stream])
        self.assertEqual(events[-1]["answer"], "部分内容")
        self.assertEqual(events[-1]["usage"]["total_tokens"], 10)
        self.assertTrue(events[-1]["usage_available"])
        self.assertTrue(client.was_truncated())

    async def test_native_repetition_stops_and_closes_upstream_early(self):
        block = "这是一段会连续重复的较长说明文字。"
        stream = Stream([chunk({"content":block * 5}), chunk({"content":"不应继续消耗"},finish="stop")])
        events = await self.collect([stream])
        self.assertTrue(events[-1]["repeated"])
        self.assertIn("已在此截断", events[-1]["answer"])
        self.assertNotIn("不应继续消耗", events[-1]["answer"])
        self.assertTrue(stream.closed)
        self.assertFalse(events[-1]["usage_available"])

    async def test_interrupted_stream_not_treated_as_complete(self):
        stream = Stream([chunk({"content":"partial"})])
        with self.assertRaises(ProtocolError):
            await self.collect([stream])
        self.assertTrue(stream.closed)


if __name__ == "__main__":
    unittest.main()
