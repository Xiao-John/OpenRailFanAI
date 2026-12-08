"""Regression tests for Security Review Wave 2 (#3, #6, #8)."""
from __future__ import annotations

import asyncio
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from app import local_inference
from app.api import local as local_api
from app.api import local_model as lm_api


def _req(host="127.0.0.1", url_host="127.0.0.1", raw_host="127.0.0.1:8000", origin=None, token=None):
    headers = {}
    if raw_host is not None:
        headers["host"] = raw_host
    if origin is not None:
        headers["origin"] = origin
    if token is not None:
        headers["x-railfan-token"] = token
    return SimpleNamespace(
        client=SimpleNamespace(host=host),
        headers=headers,
        url=SimpleNamespace(scheme="http", netloc=raw_host or url_host, hostname=url_host),
    )


def test_finding3_dns_rebinding_host_rejected():
    """Attacker Host matching Origin on loopback (DNS rebinding) must be rejected with 403."""
    rebinding = _req(
        host="127.0.0.1",
        url_host="evil.attacker.example",
        raw_host="evil.attacker.example:8000",
        origin="http://evil.attacker.example:8000",
    )
    try:
        local_api.local_mutation(rebinding)
        raise AssertionError("Expected 403 for non-loopback Host header")
    except HTTPException as exc:
        assert exc.status_code == 403


def test_finding3_per_process_local_token_enforced():
    """When RAILFAN_LOCAL_TOKEN is set, missing or wrong X-RailFan-Token must be rejected."""
    with patch.dict(os.environ, {"RAILFAN_LOCAL_TOKEN": "tok-super-secret-123"}):
        # Missing token -> 403
        try:
            local_api.local_mutation(_req())
            raise AssertionError("Expected 403 when token missing")
        except HTTPException as exc:
            assert exc.status_code == 403

        # Wrong token -> 403
        try:
            local_api.local_mutation(_req(token="wrong"))
            raise AssertionError("Expected 403 when token wrong")
        except HTTPException as exc:
            assert exc.status_code == 403

        # Correct token -> allowed
        local_api.local_mutation(_req(token="tok-super-secret-123"))


def test_finding6_local_model_requires_local_guard_and_blocks_dangerous_flags():
    remote = _req(host="203.0.113.55")
    try:
        asyncio.run(lm_api.stop_server(remote))
        raise AssertionError("Expected 403 for remote local-model/stop")
    except HTTPException as exc:
        assert exc.status_code == 403

    # Forbidden listener/model override flags must raise ValueError
    for bad in ("--host 0.0.0.0", "--port=9999", "-m /etc/passwd", "--model=/tmp/evil.gguf", "--api-key foo"):
        try:
            local_inference._clean_extra_args(bad)
            raise AssertionError(f"Expected ValueError for forbidden flag: {bad}")
        except ValueError:
            pass

    # Safe tuning flags remain allowed
    assert local_inference._clean_extra_args("-fa on -ctk q8_0 --device HTP0") == "-fa on -ctk q8_0 --device HTP0"


def test_finding8_gguf_validation_enforces_upper_byte_bound():
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "oversized.gguf.part")
        with open(p, "wb") as f:
            f.write(b"GGUF")
            f.truncate(2 * 1024 * 1024)  # 2 MB > 1.15 MB upper bound for expected_mb=1
        try:
            local_inference._validate_downloaded(p, expected_mb=1)
            raise AssertionError("Expected RuntimeError for oversized GGUF")
        except RuntimeError as exc:
            assert "异常偏大" in str(exc), str(exc)


if __name__ == "__main__":
    test_finding3_dns_rebinding_host_rejected()
    test_finding3_per_process_local_token_enforced()
    test_finding6_local_model_requires_local_guard_and_blocks_dangerous_flags()
    test_finding8_gguf_validation_enforces_upper_byte_bound()
    print("test_security_wave2 ALL PASS ✔")
