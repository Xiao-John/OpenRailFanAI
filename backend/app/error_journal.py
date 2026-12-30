"""Structured, secret-redacted error journal for OpenRailFanAI.

Captures rich diagnostic logs (error_id, timestamp, source, category, exc_type,
HTTP status, cause chain, compact traceback) into an in-memory ring buffer and
an optional local JSONL file so users and developers can inspect and copy
actionable error details without ever leaking API keys or cookies.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
import traceback
import uuid
from typing import Any

_log = logging.getLogger("railfan.errors")
_BJT = timezone(timedelta(hours=8))

_LOCK = threading.Lock()
_MAX_ENTRIES = 100
_RING: deque[dict[str, Any]] = deque(maxlen=_MAX_ENTRIES)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"""(?i)(["']?(?:api[_-]?key|token|access_token|secret|password|cookie|authorization)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\r\n,}]+)"""), r"\1[REDACTED]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"',;]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(sk-[A-Za-z0-9_\-]{12,})"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)((?:api[_-]?key|token|secret|password|cookie)\s*[:=]\s*[\"']?)[^\s\"',;&]{6,}"), r"\1[REDACTED]"),
    (re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "[REDACTED_JWT]"),
)


def redact_secrets(text: str) -> str:
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _log_file_path() -> Path:
    env = os.environ.get("ORFA_ERROR_LOG_PATH", "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "data" / "logs" / "orfa_errors.jsonl"


def _http_status(exc: BaseException) -> int | None:
    cur: BaseException | None = exc
    for _ in range(6):
        if cur is None:
            break
        for attr in ("status_code", "status"):
            v = getattr(cur, attr, None)
            if isinstance(v, int) and 100 <= v <= 599:
                return v
        resp = getattr(cur, "response", None)
        if resp is not None:
            v = getattr(resp, "status_code", None)
            if isinstance(v, int) and 100 <= v <= 599:
                return v
        cur = cur.__cause__ or cur.__context__
    return None


def _cause_chain(exc: BaseException) -> list[str]:
    chain: list[str] = []
    cur: BaseException | None = exc
    seen: set[int] = set()
    for _ in range(6):
        if cur is None or id(cur) in seen:
            break
        seen.add(id(cur))
        etype = f"{type(cur).__module__}.{type(cur).__name__}".removeprefix("builtins.")
        # Provider messages can contain request bodies, cookies or user content.
        chain.append(f"{etype}: [REDACTED]" if cur.args else etype)
        cur = cur.__cause__ or cur.__context__
    return chain


def _compact_traceback(exc: BaseException) -> str:
    # Store code locations only. format_exception also embeds source and raw values.
    frames = traceback.extract_tb(exc.__traceback__, limit=-16)
    return "\n".join(f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in frames)[:3200]


def format_error_detail(entry: dict[str, Any]) -> str:
    parts = [
        f"错误编号: {entry['error_id']}",
        f"发生时间: {entry['timestamp']}",
        f"来源模块: {entry['source']}  |  分类: {entry['category']}",
        f"异常类型: {entry['exc_type']}" + (f" (HTTP {entry['http_status']})" if entry.get("http_status") else ""),
    ]
    if entry.get("user_message"):
        parts.append(f"摘要信息: {entry['user_message']}")
    if entry.get("cause_chain"):
        parts.append("异常链:\n  " + "\n  <- ".join(entry["cause_chain"]))
    if entry.get("context"):
        ctx_str = ", ".join(f"{k}={redact_secrets(str(v))[:120]}" for k, v in entry["context"].items())
        parts.append(f"上下文: {ctx_str}")
    if entry.get("traceback"):
        parts.append("堆栈追踪:\n" + entry["traceback"])
    return "\n".join(parts)


def record_error(
    exc: BaseException,
    *,
    source: str,
    category: str = "internal",
    user_message: str = "",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error_id = f"ERR-{uuid.uuid4().hex[:6].upper()}"
    ts = datetime.now(_BJT).strftime("%Y-%m-%d %H:%M:%S+08:00")
    exc_type = f"{type(exc).__module__}.{type(exc).__name__}".removeprefix("builtins.")
    entry: dict[str, Any] = {
        "error_id": error_id,
        "timestamp": ts,
        "source": redact_secrets(source)[:160],
        "category": category,
        "exc_type": exc_type,
        "http_status": _http_status(exc),
        "user_message": redact_secrets(user_message) if user_message else "",
        "cause_chain": _cause_chain(exc),
        "context": {k: redact_secrets(str(v))[:200] for k, v in (context or {}).items()
                    if k in {"tool", "steps_done", "cards_count", "train"}},
        "traceback": _compact_traceback(exc),
    }
    entry["detail"] = format_error_detail(entry)

    with _LOCK:
        _RING.appendleft(entry)
        try:
            p = _log_file_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.exists() and p.stat().st_size > 2 * 1024 * 1024:
                lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()[-200:]
                p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    _log.error(
        "[%s] source=%s category=%s type=%s status=%s cause=%s",
        error_id,
        entry["source"],
        category,
        exc_type,
        entry["http_status"] or "-",
        entry["cause_chain"][0] if entry["cause_chain"] else "-",
    )
    return entry


def list_errors(limit: int = 50) -> list[dict[str, Any]]:
    cap = max(1, min(limit, _MAX_ENTRIES))
    with _LOCK:
        items = list(_RING)[:cap]
    if items:
        return items
    # Fallback to persisted JSONL after restart
    p = _log_file_path()
    if not p.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        for line in reversed(p.read_text(encoding="utf-8", errors="ignore").splitlines()):
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
            if len(out) >= cap:
                break
    except OSError:
        return []
    return out


def clear_errors() -> int:
    with _LOCK:
        count = len(_RING)
        _RING.clear()
        try:
            p = _log_file_path()
            if p.exists():
                p.unlink()
        except OSError:
            pass
    return count
