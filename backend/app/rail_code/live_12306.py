"""Online client for 12306's official train-number renumbering announcement page.

Target page:
    https://mobile.12306.cn/otsmobile/h5/otsbussiness/trainPrefix/trainPrefix.html?tab=t2

12306 embeds the complete official mapping table as a JSON array inside the
versioned frontend bundle (`js/trainPrefix.<hash>.js`) referenced by the H5 page.
This module dynamically discovers the current JS asset from the HTML page,
extracts the array as pure JSON data (never executing JavaScript), validates
every row, caches the resulting `AliasIndex` in memory, and optionally syncs it
into `dict.db` (`rail_code_snapshot`).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import logging
import re
import time
from urllib.parse import urljoin

from app.rail_code.parser import is_train_code
from app.tools._http import BROWSER_HEADERS, get_client

_log = logging.getLogger("railfan.rail_code.live")

PAGE_URL = (
    "https://mobile.12306.cn/otsmobile/h5/otsbussiness/"
    "trainPrefix/trainPrefix.html?tab=t2"
)
_TRAIN_PREFIX_JS_RE = re.compile(r"(?:^|/)trainPrefix\.[a-f0-9]+\.js(?:\?.*)?$", re.I)
_EXPORT_ARRAY_RE = re.compile(r"\b[A-Za-z_$][\w$]*\.exports\s*=\s*(?=\[\[)")
_MAX_HTML_BYTES = 512 * 1024
_MAX_JS_BYTES = 2 * 1024 * 1024
_DEFAULT_EFFECTIVE_DATE = "2026-11-25"


class _ScriptSrcParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.srcs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "script":
            return
        for key, value in attrs:
            if key.lower() == "src" and value:
                self.srcs.append(value.strip())


def discover_bundle_url(html: str, base_url: str = PAGE_URL) -> tuple[str, str]:
    """Return `(full_url, asset_name)` for `trainPrefix.<hash>.js` from the H5 HTML."""
    parser = _ScriptSrcParser()
    parser.feed(html)
    for src in parser.srcs:
        if _TRAIN_PREFIX_JS_RE.search(src):
            full = urljoin(base_url, src)
            asset = full.split("?", 1)[0].rsplit("/", 1)[-1]
            return full, asset
    raise ValueError("未在 12306 公告页中找到 trainPrefix 脚本地址")


def extract_rows_from_bundle(raw_js: bytes, effective_date: str = _DEFAULT_EFFECTIVE_DATE) -> list[list[str]]:
    """Safely extract and validate `[old, origin, destination, new]` rows from the JS bundle."""
    if len(raw_js) > _MAX_JS_BYTES:
        raise ValueError("12306 车次脚本体积超出上限")
    text = raw_js.decode("utf-8")
    decoder = json.JSONDecoder()
    candidates: list[list[list[str]]] = []

    for match in _EXPORT_ARRAY_RE.finditer(text):
        try:
            table, _ = decoder.raw_decode(text, match.end())
        except json.JSONDecodeError:
            continue
        if not isinstance(table, list) or len(table) < 100:
            continue
        valid_rows: list[tuple[str, str, str, str]] = []
        valid = True
        for row in table:
            if not isinstance(row, list) or len(row) != 4:
                valid = False
                break
            if any(not isinstance(v, str) or not v.strip() or len(v.strip()) > 100 for v in row):
                valid = False
                break
            old, origin, dest, new = (v.strip() for v in row)
            old_u, new_u = old.upper(), new.upper()
            if origin == dest:
                valid = False
                break
            if not is_train_code(old_u, effective_date) or not is_train_code(new_u, effective_date):
                valid = False
                break
            valid_rows.append((old_u, origin, dest, new_u))
        if valid and valid_rows:
            candidates.append([list(r) for r in sorted(set(valid_rows))])

    if len(candidates) != 1:
        raise ValueError(f"未能唯一识别 12306 车次对照数组（命中 {len(candidates)} 个候选）")
    return candidates[0]


async def fetch_live_train_prefix(
    *,
    page_url: str = PAGE_URL,
    timeout: float = 15.0,
) -> dict:
    """Fetch the live 12306 `trainPrefix.html?tab=t2` page & bundle, returning a validated snapshot."""
    client = await get_client()
    headers = {
        **BROWSER_HEADERS,
        "Referer": page_url,
        "Accept": "text/html,application/javascript,*/*;q=0.8",
    }

    html_resp = await client.get(page_url, headers=headers, timeout=timeout)
    html_resp.raise_for_status()
    if len(html_resp.content) > _MAX_HTML_BYTES:
        raise ValueError("12306 公告页响应过大")
    html_text = html_resp.text

    bundle_url, asset_name = discover_bundle_url(html_text, base_url=str(html_resp.url))

    js_resp = await client.get(bundle_url, headers=headers, timeout=timeout)
    js_resp.raise_for_status()
    raw_js = js_resp.content

    rows = extract_rows_from_bundle(raw_js, effective_date=_DEFAULT_EFFECTIVE_DATE)
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sha = hashlib.sha256(raw_js).hexdigest()
    snapshot = {
        "effective_origin_date": _DEFAULT_EFFECTIVE_DATE,
        "asset": asset_name,
        "sha256": sha,
        "source_url": page_url,
        "script_url": bundle_url,
        "fetched_at": fetched_at,
        "rows": rows,
    }
    return {
        "snapshot": snapshot,
        "asset": asset_name,
        "script_url": bundle_url,
        "fetched_at": fetched_at,
        "record_count": len(rows),
        "alias_count": sum(r[0] != r[3] for r in rows),
        "unchanged_count": sum(r[0] == r[3] for r in rows),
    }


class TrainPrefix12306Provider:
    """In-memory TTL-cached live lookup provider backed by 12306 `trainPrefix.html?tab=t2`."""

    def __init__(self, *, page_url: str = PAGE_URL, ttl_s: float = 3600.0, timeout: float = 15.0) -> None:
        self.page_url = page_url
        self.ttl_s = ttl_s
        self.timeout = timeout
        self._lock = asyncio.Lock()
        self._index = None
        self._meta: dict | None = None
        self._loaded_at: float = 0.0

    def invalidate(self) -> None:
        self._index = None
        self._meta = None
        self._loaded_at = 0.0

    async def _ensure_index(self, *, force: bool = False):
        from app.rail_code.lookup import AliasIndex

        now = time.monotonic()
        if not force and self._index is not None and (now - self._loaded_at) < self.ttl_s:
            return self._index, self._meta
        async with self._lock:
            now = time.monotonic()
            if not force and self._index is not None and (now - self._loaded_at) < self.ttl_s:
                return self._index, self._meta
            fetched = await fetch_live_train_prefix(page_url=self.page_url, timeout=self.timeout)
            payload = json.dumps(fetched["snapshot"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._index = AliasIndex(payload)
            self._meta = fetched
            self._loaded_at = time.monotonic()
            _log.info(
                "12306 live trainPrefix loaded: asset=%s rows=%d aliases=%d",
                fetched["asset"],
                fetched["record_count"],
                fetched["alias_count"],
            )
            return self._index, self._meta

    async def lookup(self, q: str, day: str) -> list[dict]:
        index, _meta = await self._ensure_index()
        rows = index.lookup(q, day)
        return [{**r, "source": f"{self.page_url}（在线）"} for r in rows]

    async def sync_to_dictionary(self, path=None) -> dict:
        """Fetch live 12306 table and atomically install into local `dict.db`."""
        from app.rail_code import dictionary as dict_snap
        from app.rail_code import lookup as lookup_mod

        _index, meta = await self._ensure_index(force=True)
        res = dict_snap.install(meta["snapshot"], meta["fetched_at"], path=path)
        lookup_mod._INDEX_STAMP = None
        return {
            "status": res["status"],
            "revision": res["revision"],
            "asset": meta["asset"],
            "script_url": meta["script_url"],
            "source_url": self.page_url,
            "fetched_at": meta["fetched_at"],
            "record_count": meta["record_count"],
            "alias_count": meta["alias_count"],
            "unchanged_count": meta["unchanged_count"],
        }


LIVE_PROVIDER = TrainPrefix12306Provider()
