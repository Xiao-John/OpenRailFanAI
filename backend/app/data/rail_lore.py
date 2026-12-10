"""Sub-millisecond local railfan lore / slang / railway basics matcher and lookup.

Powering two layers of the 3-tier railfan memory architecture:
  - Layer 2 (Pre-turn Auto-RAG): ``match_context(text)`` scans the user's message
    in <1ms against ``rail_lore`` in ``dict.db`` and returns compact background
    hints for any matched long-tail nicknames, slang, or technical terms.
  - Layer 3 (Deep Knowledge Lookup): ``search_knowledge(query)`` provides explicit
    detailed lookup for ``rail_knowledge_lookup`` tool calls.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

from app.data.dict import db_path

TABLES = ("rail_lore",)
SCHEMA = """
CREATE TABLE IF NOT EXISTS rail_lore (
    lore_id     TEXT PRIMARY KEY,
    term        TEXT NOT NULL,
    aliases     TEXT NOT NULL DEFAULT '[]',
    category    TEXT NOT NULL,
    formal_ref  TEXT NOT NULL DEFAULT '',
    summary     TEXT NOT NULL,
    usage_hint  TEXT NOT NULL DEFAULT '',
    confidence  TEXT NOT NULL DEFAULT 'medium',
    mentions    INTEGER NOT NULL DEFAULT 1,
    is_core     INTEGER NOT NULL DEFAULT 0,
    sources     TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_rail_lore_term ON rail_lore(term);
CREATE INDEX IF NOT EXISTS idx_rail_lore_cat ON rail_lore(category, mentions DESC);
"""

_LOCK = threading.Lock()
_CACHE_SIG: tuple[str, int, int] | None = None
_ENTRIES: list[dict[str, Any]] = []
_TOKEN_TO_INDICES: dict[str, list[int]] = {}
_MATCH_RE: re.Pattern[str] | None = None

# Generic words that should not trigger auto-RAG on their own unless paired with railway context
_STOP_TOKENS = frozenset({
    "高铁", "动车", "火车", "铁路", "列车", "车站", "机车", "客车", "货车",
    "北京", "上海", "广州", "深圳", "成都", "武汉", "南京", "杭州", "西安", "郑州",
    "路线", "线路", "速度", "时刻", "车次", "票价", "余票", "安全", "摄影", "拍车",
    "车迷", "铁道", "中国", "国家", "系统", "技术", "信号", "轨道", "车厢", "座位",
})


def _db_signature(path: Path) -> tuple[str, int, int] | None:
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _ensure_loaded() -> None:
    global _CACHE_SIG, _ENTRIES, _TOKEN_TO_INDICES, _MATCH_RE
    path = db_path()
    sig = _db_signature(path)
    if sig is None:
        return
    with _LOCK:
        if _CACHE_SIG == sig:
            return
        entries: list[dict[str, Any]] = []
        token_map: dict[str, list[int]] = {}
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rail_lore'"
            ).fetchone()
            if exists:
                rows = conn.execute(
                    "SELECT lore_id, term, aliases, category, formal_ref, summary, usage_hint, "
                    "confidence, mentions, is_core FROM rail_lore "
                    "ORDER BY is_core DESC, mentions DESC, LENGTH(term) DESC"
                ).fetchall()
                for row in rows:
                    try:
                        aliases = json.loads(row["aliases"] or "[]")
                        if not isinstance(aliases, list):
                            aliases = []
                    except ValueError:
                        aliases = []
                    idx = len(entries)
                    entry = {
                        "lore_id": row["lore_id"],
                        "term": row["term"],
                        "aliases": [str(a).strip() for a in aliases if isinstance(a, str) and str(a).strip()],
                        "category": row["category"],
                        "formal_ref": row["formal_ref"] or "",
                        "summary": row["summary"] or "",
                        "usage_hint": row["usage_hint"] or "",
                        "confidence": row["confidence"] or "medium",
                        "mentions": int(row["mentions"] or 1),
                        "is_core": bool(row["is_core"]),
                    }
                    entries.append(entry)
                    # Register tokens >= 2 chars (skip generic stop words for auto-RAG)
                    for raw_tok in [entry["term"], *entry["aliases"]]:
                        tok = raw_tok.strip()
                        tok_low = tok.lower()
                        if len(tok) < 2 or tok in _STOP_TOKENS or tok_low in _STOP_TOKENS:
                            continue
                        # Avoid pure 2-letter ASCII abbreviations that collide with normal text
                        if len(tok) == 2 and tok.isascii() and tok.isalpha():
                            continue
                        token_map.setdefault(tok_low, []).append(idx)
            conn.close()
        except sqlite3.Error:
            return

        if token_map:
            # Longest tokens first so "红神龙" beats "神龙" and "CR400BF-GZ" beats "CR400BF"
            ordered = sorted(token_map.keys(), key=len, reverse=True)
            _MATCH_RE = re.compile("|".join(re.escape(t) for t in ordered), re.IGNORECASE)
        else:
            _MATCH_RE = None
        _ENTRIES = entries
        _TOKEN_TO_INDICES = token_map
        _CACHE_SIG = sig


def match_context(text: str, *, max_items: int = 5, skip_core: bool = True) -> list[dict[str, Any]]:
    """Sub-millisecond scan of ``text`` returning matched railfan lore / slang entries.

    When ``skip_core=True``, entries already embedded in the static Top-100 prompt
    lattice are skipped unless no long-tail matches are found, avoiding redundant tokens.
    """
    if not text or not text.strip():
        return []
    _ensure_loaded()
    regex = _MATCH_RE
    if regex is None:
        return []
    hits: list[dict[str, Any]] = []
    seen: set[int] = set()
    for match in regex.finditer(text):
        tok_low = match.group(0).lower()
        for idx in _TOKEN_TO_INDICES.get(tok_low, ()):
            if idx in seen:
                continue
            entry = _ENTRIES[idx]
            if skip_core and entry.get("is_core"):
                continue
            seen.add(idx)
            hits.append(entry)
            if len(hits) >= max_items:
                return hits
    return hits


def format_auto_rag_hint(hits: list[dict[str, Any]]) -> str:
    """Render compact silent background hints for the model (never shown to user)."""
    if not hits:
        return ""
    lines = ["[铁圈背景参考（静默内化，自然接梗，不必生硬解释，查工具时自动落回正式型号/术语）]"]
    for h in hits:
        ref = f"（正式：{h['formal_ref']}）" if h.get("formal_ref") else ""
        hint = f"｜{h['usage_hint']}" if h.get("usage_hint") else ""
        lines.append(f"- {h['term']}{ref}：{h['summary']}{hint}")
    return "\n".join(lines)


def search_knowledge(query: str, *, category: str = "", limit: int = 8) -> list[dict[str, Any]]:
    """Explicit search over `rail_lore` for deep-dive knowledge tool queries."""
    _ensure_loaded()
    q = (query or "").strip().lower()
    cap = max(1, min(limit, 20))
    if not q and not category:
        return _ENTRIES[:cap]
    # Support category-only browsing (e.g. from human workbench category chips)
    if category and q in ("", "*", "all", "全部", category.lower()):
        cat_hits = [e for e in _ENTRIES if e["category"] == category]
        cat_hits.sort(key=lambda e: (-e["mentions"], e["term"]))
        return cat_hits[:cap]
    scored: list[tuple[int, dict[str, Any]]] = []
    tokens = [t for t in re.split(r"[\s,，、/]+", q) if t]
    for e in _ENTRIES:
        if category and e["category"] != category:
            continue
        score = 0
        term_l = e["term"].lower()
        ref_l = e["formal_ref"].lower()
        aliases_l = [a.lower() for a in e["aliases"]]
        body_l = f"{e['summary']} {e['usage_hint']}".lower()
        if q == term_l or q in aliases_l or (ref_l and q == ref_l):
            score += 100
        elif q in term_l or any(q in a for a in aliases_l):
            score += 60
        elif q in ref_l:
            score += 45
        elif q in body_l:
            score += 20
        else:
            for tok in tokens:
                if tok in term_l or any(tok in a for a in aliases_l):
                    score += 25
                elif tok in ref_l or tok in body_l:
                    score += 10
        if score > 0:
            score += min(10, e["mentions"])
            scored.append((score, e))
    scored.sort(key=lambda item: (-item[0], -item[1]["mentions"], item[1]["term"]))
    return [item[1] for item in scored[: max(1, min(limit, 20))]]
