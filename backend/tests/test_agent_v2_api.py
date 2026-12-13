"""Chat transport contracts, including cancellation while an upstream is silent."""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from starlette.requests import Request as StarletteRequest

from app.api import chat
from app.models import ChatRequest
from app.memory_v2.context import memory_prompt


class Request:
    disconnected = False

    async def is_disconnected(self):
        return self.disconnected


async def events(response):
    result = []
    async for part in response.body_iterator:
        result.append(json.loads(part.removeprefix("data: ").strip()))
    return result


class ChatTransport(unittest.IsolatedAsyncioTestCase):
    async def test_block_preserves_v2_contract(self):
        value = {"answer": "结果", "tool_steps": [{"call_id": "c1"}],
                 "display_results": [], "error": None, "answer_policy": "realtime"}
        async def run(message, **kwargs):
            self.assertEqual(message, "问题")
            self.assertEqual(memory_prompt(), "")
            self.assertEqual(kwargs["history"], [{"role": "user", "content": "上文"}])
            return value
        with patch.object(chat, "_runtime", return_value=SimpleNamespace(run=run)):
            answer = await chat.chat(ChatRequest(message="问题", history=[{"role":"user","content":"上文"}]))
        self.assertEqual(answer, value)
        self.assertEqual(memory_prompt(), "")

    async def test_done_terminal_even_if_upstream_would_repeat(self):
        closed = False
        async def stream(*args, **kwargs):
            nonlocal closed
            try:
                yield {"type": "done", "answer": "完整回答"}
                yield {"type": "done", "answer": "重复"}
            finally:
                closed = True
        with patch.object(chat, "_runtime", return_value=SimpleNamespace(run_stream=stream)):
            response = await chat.chat_stream(ChatRequest(message="问题"), Request())
            result = await events(response)
        self.assertEqual([e["type"] for e in result], ["done"])
        self.assertTrue(closed)

    async def test_done_while_starlette_checks_disconnect_closes_stream(self):
        # Starlette uses a cancelled AnyIO scope to poll receive(). Completing
        # during that poll can consume the watcher task's cancellation as well.
        polling = asyncio.Event()
        closed = asyncio.Event()

        async def receive():
            polling.set()
            await asyncio.Future()

        request = StarletteRequest({"type": "http", "headers": [], "path": "/api/chat/stream"}, receive)

        async def stream(*args, **kwargs):
            try:
                await polling.wait()
                yield {"type": "done", "answer": "铁路新闻"}
            finally:
                closed.set()

        with patch.object(chat, "_runtime", return_value=SimpleNamespace(run_stream=stream)):
            response = await chat.chat_stream(ChatRequest(message="铁路新闻"), request)
            task = asyncio.create_task(events(response))
            try:
                completed, _ = await asyncio.wait({task}, timeout=1)
                self.assertIn(task, completed, "terminal event must release the response")
                self.assertEqual(task.result(), [{"type": "done", "answer": "铁路新闻"}])
                self.assertTrue(closed.is_set())
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_failure_keeps_cards_and_emits_one_done(self):
        card = {"kind": "train_schedule", "card_id": "c1:0", "status": "success"}
        async def stream(*args, **kwargs):
            yield {"type": "display_result", "card": card}
            yield {"type": "answer", "delta": "已取得时刻"}
            raise RuntimeError("upstream secret must never escape")
        with patch.object(chat, "_runtime", return_value=SimpleNamespace(run_stream=stream)):
            result = await events(await chat.chat_stream(ChatRequest(message="问题"), Request()))
        self.assertEqual([e["type"] for e in result], ["display_result", "answer", "error", "done"])
        self.assertEqual(result[-1]["display_results"], [card])
        self.assertEqual(result[-1]["answer"], "已取得时刻")
        self.assertNotIn("secret", json.dumps(result))

    async def test_disconnect_cancels_silent_upstream(self):
        started, closed = asyncio.Event(), asyncio.Event()
        request = Request()
        async def stream(*args, **kwargs):
            try:
                started.set()
                await asyncio.Future()
                yield {}
            finally:
                closed.set()
        with patch.object(chat, "_runtime", return_value=SimpleNamespace(run_stream=stream)):
            response = await chat.chat_stream(ChatRequest(message="问题"), request)
            task = asyncio.create_task(events(response))
            await started.wait()
            request.disconnected = True
            self.assertEqual(await asyncio.wait_for(task, 1), [])
        self.assertTrue(closed.is_set())

    async def test_capabilities_scoped_to_main(self):
        with patch.dict(os.environ, {"APP_VARIANT": "main"}):
            self.assertIn("agent_v2", (await chat.sessions_info())["supported_client_capabilities"])
        with patch.dict(os.environ, {"APP_VARIANT": "lm"}):
            self.assertNotIn("agent_v2", (await chat.sessions_info()).get("supported_client_capabilities", []))


if __name__ == "__main__":
    unittest.main()
