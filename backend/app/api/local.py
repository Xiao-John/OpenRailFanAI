"""Shared guard for explicit device-local operations.

Defense-in-depth layers:
  1. Peer socket must be loopback (`127.0.0.1` / `::1`).
  2. Host authority must be a canonical loopback host (blocks DNS rebinding where
     attacker-controlled `Host` equals `Origin`).
  3. Cross-site browser fetches (`Sec-Fetch-Site: cross-site`) and mismatched
     `Origin` headers are rejected.
  4. When `RAILFAN_LOCAL_TOKEN` is configured by the process launcher, callers
     must present a constant-time matching `X-RailFan-Token` header.
"""
import hmac
import ipaddress
import os
from urllib.parse import urlparse
from fastapi import HTTPException, Request

_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]", "testserver", "local"})


def _is_canonical_loopback_host(request: Request) -> bool:
    host = (getattr(request.url, "hostname", None) or "").strip().lower()
    if host and host not in _ALLOWED_LOOPBACK_HOSTS:
        return False
    raw_host = (request.headers.get("host") or "").strip().lower()
    if raw_host:
        parsed = urlparse(f"http://{raw_host}")
        if (parsed.hostname or "") not in _ALLOWED_LOOPBACK_HOSTS:
            return False
    return True


def local_mutation(request: Request):
    try:
        local = ipaddress.ip_address(request.client.host).is_loopback
    except (ValueError, AttributeError):
        local = False
    origin = request.headers.get('origin')
    if (
        not local
        or not _is_canonical_loopback_host(request)
        or request.headers.get('sec-fetch-site') == 'cross-site'
        or (origin and (urlparse(origin).scheme, urlparse(origin).netloc) != (request.url.scheme, request.url.netloc))
    ):
        raise HTTPException(403, detail={'code': 'local_only', 'message': '此操作仅允许本机应用明确发起'})

    expected_token = os.environ.get("RAILFAN_LOCAL_TOKEN", "").strip()
    if expected_token:
        provided = (request.headers.get("x-railfan-token") or "").strip()
        if not provided or not hmac.compare_digest(provided, expected_token):
            raise HTTPException(403, detail={'code': 'local_token_required', 'message': '缺少或无效的本机应用凭证'})
