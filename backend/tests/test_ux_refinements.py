"""Regression tests for personality.md AI refinement and per-turn thinking toggle."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
import httpx

from app.api import assistant_personality as pers_api
from app.assistant_personality.store import Store as PersonalityStore
from app.llm import client as llm_client
from app.llm.providers import Provider


def test_personality_refine_merges_via_llm_and_strips_fence():
    with tempfile.TemporaryDirectory() as td:
        store = PersonalityStore(Path(td) / "personality.md")
        app = FastAPI()
        app.include_router(pers_api.router, prefix="/api")

        async def run():
            with patch.object(pers_api, "get_store", return_value=store), \
                 patch.object(pers_api, "get_settings", return_value=SimpleNamespace(llm_mock=False)), \
                 patch.object(pers_api, "get_profile_store") as profile, \
                 patch.object(pers_api.client, "chat", new=AsyncMock(
                     return_value="```markdown\n# 风格\n- 回答简洁克制，少用感叹号。\n```"
                 )):
                profile.return_value.get.return_value = {"name": "测试助手"}
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
                    base_url="http://localhost",
                ) as c:
                    before = (await c.get("/api/assistant/personality")).json()
                    r = await c.post(
                        "/api/assistant/personality/refine",
                        json={"instruction": "回答简洁克制，少用感叹号", "expected_revision": before["revision"]},
                    )
                    assert r.status_code == 200, r.text
                    after = r.json()
                    assert after["revision"] == before["revision"] + 1
                    assert "```" not in after["content"]
                    assert "少用感叹号" in after["content"]
                    assert store.get()["content"] == after["content"]

        asyncio.run(run())


def test_thinking_toggle_kwargs_for_deepseek_zhipu_and_custom():
    cases = [
        Provider(id="deepseek", label="DeepSeek", base_url="https://api.deepseek.com", model="deepseek-flash", api_key="k",
                 no_think_body={"thinking": {"type": "disabled"}}),
        Provider(id="zhipu", label="Zhipu", base_url="https://open.bigmodel.cn/api/paas/v4", model="glm-5.3", api_key="k",
                 no_think_body={"thinking": {"type": "disabled"}}),
        Provider(id="custom_1", label="Custom GLM", base_url="https://open.bigmodel.cn/api/paas/v4", model="glm-5.3", api_key="k"),
    ]
    for prov in cases:
        tok = llm_client._ACTIVE_PROVIDER.set({"thinking_enabled": True})
        try:
            kw_on = llm_client._kwargs_for(
                "chat_completions", prov, messages=[{"role": "user", "content": "hi"}],
                model=prov.model, temperature=0.3, max_tokens=256, json_mode=False, no_think=False, dropped=set(),
            )
            assert kw_on.get("extra_body", {}).get("thinking") == {"type": "enabled"}, (prov.id, kw_on)
        finally:
            llm_client._ACTIVE_PROVIDER.reset(tok)

        tok = llm_client._ACTIVE_PROVIDER.set({"thinking_enabled": False})
        try:
            kw_off = llm_client._kwargs_for(
                "chat_completions", prov, messages=[{"role": "user", "content": "hi"}],
                model=prov.model, temperature=0.3, max_tokens=256, json_mode=False, no_think=True, dropped=set(),
            )
            assert kw_off.get("extra_body", {}).get("thinking") == {"type": "disabled"}, (prov.id, kw_off)
        finally:
            llm_client._ACTIVE_PROVIDER.reset(tok)


if __name__ == "__main__":
    test_personality_refine_merges_via_llm_and_strips_fence()
    test_thinking_toggle_kwargs_for_deepseek_zhipu_and_custom()
    print("test_ux_refinements ALL PASS ✔")
