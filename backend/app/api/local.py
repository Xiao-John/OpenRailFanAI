"""Shared guard for explicit device-local operations."""
import ipaddress
from urllib.parse import urlparse
from fastapi import HTTPException, Request


def local_mutation(request: Request):
    try:
        local = ipaddress.ip_address(request.client.host).is_loopback
    except (ValueError, AttributeError):
        local = False
    origin = request.headers.get('origin')
    if (not local or request.headers.get('sec-fetch-site') == 'cross-site'
            or (origin and (urlparse(origin).scheme, urlparse(origin).netloc) != (request.url.scheme, request.url.netloc))):
        raise HTTPException(403, detail={'code': 'local_only', 'message': '此操作仅允许本机应用明确发起'})
