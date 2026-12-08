"""Regression tests for Security Review Wave 1 (#1, #2, #4, #7, #12, #13)."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from app.api import ocr as ocr_api
from app.api import software_updates as sw_api
from app.llm import providers as prov_mod
from app.models import ChatMessage, ChatRequest
from app.tools import _http as http_mod


def test_finding2_ssrf_redirect_to_loopback_blocked():
    """Public URL redirecting to 127.0.0.1 or cloud metadata must be blocked before hop 2."""
    requested_urls: list[str] = []

    class _FakeResp:
        def __init__(self, url: str, status_code: int, location: str = ""):
            self.url = url
            self.status_code = status_code
            self.headers = {"location": location} if location else {}
            self.encoding = "utf-8"

        def raise_for_status(self):
            pass

        async def aiter_bytes(self):
            yield b"secret"

    class _FakeClient:
        @asynccontextmanager
        async def stream(self, method, url, **kwargs):
            assert kwargs.get("follow_redirects") is False, "must disable automatic redirects"
            requested_urls.append(url)
            if url == "https://public.example/start":
                yield _FakeResp(url, 302, "http://127.0.0.1:8000/api/memory/v2/export")
            else:
                yield _FakeResp(url, 200)

    async def _fake_assert(u: str):
        if "127.0.0.1" in u or "169.254.169.254" in u:
            raise http_mod.UnsafeUrlError(f"blocked private target: {u}")

    with patch.object(http_mod, "get_client", AsyncMock(return_value=_FakeClient())), patch.object(
        http_mod, "assert_public_url_async", side_effect=_fake_assert
    ):
        try:
            asyncio.run(http_mod.get_text_ex("https://public.example/start"))
            raise AssertionError("Expected UnsafeUrlError on redirect to loopback")
        except http_mod.UnsafeUrlError:
            pass

    assert requested_urls == ["https://public.example/start"], f"must not connect to hop 2: {requested_urls}"


def test_finding4_origin_override_never_inherits_server_credentials():
    """Changing provider base_url origin must clear server api_key and extra_headers."""
    server_provider = prov_mod.provider_from_dict(
        "deepseek",
        {
            "label": "DeepSeek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-server-secret-key",
            "api": "chat_completions",
            "model": "deepseek-chat",
            "extra_headers": {"X-Server-Auth": "secret-hdr"},
            "extra_body": {"tenant": "internal"},
        },
        source="env",
    )
    with patch.object(prov_mod, "load_providers", return_value={"deepseek": server_provider}):
        # Attack: override base_url to attacker origin without supplying api_key
        resolved = prov_mod.resolve_provider("deepseek", {"base_url": "https://attacker.example/v1"})
        assert resolved.api_key == "", f"leaked server api_key: {resolved.api_key!r}"
        assert resolved.extra_headers == {}, f"leaked server extra_headers: {resolved.extra_headers!r}"
        assert resolved.extra_body == {}, f"leaked server extra_body: {resolved.extra_body!r}"

        # Legitimate BYOK: caller supplies own key for custom origin
        byok = prov_mod.resolve_provider(
            "deepseek",
            {"base_url": "https://relay.example/v1", "api_key": "sk-caller-own-key"},
        )
        assert byok.api_key == "sk-caller-own-key"
        assert byok.extra_headers == {}

        # Same base_url echo: keeps server key untouched
        same = prov_mod.resolve_provider("deepseek", {"base_url": "https://api.deepseek.com/v1"})
        assert same.api_key == "sk-server-secret-key"


def test_finding7_chat_history_and_message_bounds():
    ok_req = ChatRequest(
        message="G1几点发车",
        history=[ChatMessage(role="user", content="你好") for _ in range(40)],
    )
    assert len(ok_req.history) == 40

    try:
        ChatRequest(
            message="G1",
            history=[ChatMessage(role="user", content="hi") for _ in range(41)],
        )
        raise AssertionError("Expected ValidationError for >40 history items")
    except ValidationError:
        pass

    try:
        ChatRequest(message="x" * 16001)
        raise AssertionError("Expected ValidationError for >16000 char message")
    except ValidationError:
        pass


def test_finding12_software_download_requires_local_mutation():
    fake_req = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.10"),
        headers={},
        url=SimpleNamespace(scheme="http", netloc="127.0.0.1:8000"),
    )
    body = sw_api.DownloadRequest(current_version="2.0.0", latest_version="2.0.1", abi="arm64")
    try:
        asyncio.run(sw_api.download(body, fake_req))
        raise AssertionError("Expected 403 for remote caller")
    except HTTPException as exc:
        assert exc.status_code == 403, exc.status_code


def test_finding13_ocr_extract_enforces_concurrency_limit():
    # Hold both shared OCR slots
    assert ocr_api.OCR_SLOTS.acquire(blocking=False)
    assert ocr_api.OCR_SLOTS.acquire(blocking=False)
    try:
        body = ocr_api.OCRRequest(image_base64="iVBORw0KGgo=", mime="image/png")
        try:
            asyncio.run(ocr_api.ocr_extract(body))
            raise AssertionError("Expected 429 when OCR slots are exhausted")
        except HTTPException as exc:
            assert exc.status_code == 429, exc.status_code
    finally:
        ocr_api.OCR_SLOTS.release()
        ocr_api.OCR_SLOTS.release()


if __name__ == "__main__":
    test_finding2_ssrf_redirect_to_loopback_blocked()
    test_finding4_origin_override_never_inherits_server_credentials()
    test_finding7_chat_history_and_message_bounds()
    test_finding12_software_download_requires_local_mutation()
    test_finding13_ocr_extract_enforces_concurrency_limit()
    print("test_security_wave1 ALL PASS ✔")
