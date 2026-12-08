#!/usr/bin/env python3
"""Extract structured railfan lore, nicknames, slang, and railway basics from Bilibili articles.

Uses OpenAI-compatible LLM endpoint (e.g. SCNet GLM-5.3-Flash) with async concurrency,
merges & deduplicates across articles, imports into `dict.db` (`rail_lore` table),
and optionally synthesizes the compact Top-100 static prompt lattice.

Usage:
    python3 scripts/extract_rail_lore.py \
        --input backend/data/bili_lore_articles.jsonl \
        --output backend/data/rail_lore_raw.jsonl \
        --dict-db backend/data/dict.db \
        --concurrency 12 --reasoning-effort low
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

import httpx

CATEGORIES = (
    "emu_nickname",    # 动车组外号/昵称
    "loco_nickname",   # 机车/普速客车外号/昵称
    "bureau_depot",    # 铁路局/动车所/机务段简称与外号
    "railfan_slang",   # 运转/拍车/购票/车迷黑话
    "rail_basics",     # 铁路基础知识（车次、信号、列控、编组、接触网、限界等）
    "rail_meme",       # 铁圈经典名场面/热梗/文化典故
)

SYSTEM_PROMPT = """你是资深中国铁路车迷兼铁路知识库编辑。请从给定的 B 站铁路专栏正文中，抽取**真实、具体、有价值的铁路热梗、车型外号、车迷黑话、路局/段所简称或铁路基础知识**。

严格遵守以下纪律：
1. **只抽原文明确出现并有解释或明确指向的词条**，绝不编造、绝不脑补原文没有的型号对应。
2. 过滤掉纯游记流水账、纯机位路线描述、无信息量的泛泛感慨（如果没有可抽取的梗或知识点，返回 `{"entries": []}`）。
3. 每条必须严格按以下 JSON schema 输出：
{
  "entries": [
    {
      "term": "主词条名（如：蓝暖男、垃圾桶、烧火棍、立折、电分相、沪虹、CTCS-3）",
      "aliases": ["同义别名或常见变体，没有则 []"],
      "category": "emu_nickname | loco_nickname | bureau_depot | railfan_slang | rail_basics | rail_meme",
      "formal_ref": "对应的正式车型/路局/铁路术语（如 CR400BF、CR200J、HXD3D、上海局虹桥动车所；无明确正式对应则空串）",
      "summary": "1-2 句精炼准确的中文释义（<=90字），讲清含义、由来或关键区别",
      "usage_hint": "简短语境提示（如：车迷爱称，查交路用 CR400BF；或：调侃语境，指CR200J动力集中动车组；科普词条写核心要点）",
      "confidence": "high | medium"
    }
  ]
}
只输出合法 JSON 对象，不要输出任何额外文字或 markdown 围栏。"""

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n```\s*$", re.S | re.I)


def _strip_json(raw: str) -> dict[str, Any] | None:
    s = (raw or "").strip()
    m = _FENCE_RE.match(s)
    if m:
        s = m.group(1).strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        # Try extracting first {...} block
        start, end = s.find("{"), s.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(s[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except ValueError:
                return None
    return None


def _norm_key(term: str) -> str:
    return re.sub(r"[\s\-_·・()（）「」『』\"'‘’]+", "", (term or "").strip()).lower()


async def extract_one(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    base_url: str,
    api_key: str,
    model: str,
    reasoning_effort: str,
    article: dict[str, Any],
    max_chars: int,
) -> dict[str, Any]:
    cv_id = str(article.get("cv_id") or "")
    title = str(article.get("title") or "").strip()
    text = str(article.get("text") or "").strip()[:max_chars]
    user_msg = f"标题：{title}\n来源：cv{cv_id}\n\n正文：\n{text}"

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_msg},
        ],
        "temperature": 0.15,
        "max_tokens": 2200,
    }
    if reasoning_effort and reasoning_effort != "none":
        payload["reasoning_effort"] = reasoning_effort
    else:
        payload["thinking"] = {"type": "disabled"}

    async with sem:
        for attempt in range(3):
            try:
                r = await client.post(
                    f"{base_url.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=payload,
                    timeout=90.0,
                )
                if r.status_code == 429 or r.status_code >= 500:
                    await asyncio.sleep(2 ** (attempt + 1))
                    continue
                r.raise_for_status()
                data = r.json()
                content = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
                parsed = _strip_json(content)
                entries = []
                if parsed and isinstance(parsed.get("entries"), list):
                    for e in parsed["entries"]:
                        if not isinstance(e, dict):
                            continue
                        term = str(e.get("term") or "").strip()
                        summary = str(e.get("summary") or "").strip()
                        cat = str(e.get("category") or "").strip()
                        if not term or len(term) > 32 or not summary or cat not in CATEGORIES:
                            continue
                        aliases = [
                            str(a).strip() for a in (e.get("aliases") or [])
                            if isinstance(a, str) and str(a).strip() and str(a).strip() != term
                        ]
                        entries.append({
                            "term": term,
                            "aliases": aliases[:8],
                            "category": cat,
                            "formal_ref": str(e.get("formal_ref") or "").strip()[:80],
                            "summary": summary[:220],
                            "usage_hint": str(e.get("usage_hint") or "").strip()[:140],
                            "confidence": "high" if e.get("confidence") == "high" else "medium",
                        })
                return {
                    "cv_id": cv_id,
                    "title": title,
                    "url": article.get("url") or (f"https://www.bilibili.com/read/cv{cv_id}" if cv_id else ""),
                    "ok": True,
                    "entries": entries,
                }
            except Exception as exc:
                if attempt == 2:
                    return {"cv_id": cv_id, "title": title, "ok": False, "error": f"{type(exc).__name__}: {exc}", "entries": []}
                await asyncio.sleep(1.5 * (attempt + 1))
    return {"cv_id": cv_id, "title": title, "ok": False, "entries": []}


def import_to_db(raw_jsonl: Path, db_path: Path, seed_json: Path | None = None) -> dict[str, int]:
    """Merge extracted entries + curated seed entries into `dict.db` `rail_lore` table."""
    merged: dict[str, dict[str, Any]] = {}

    def add_entry(e: dict[str, Any], source_url: str = "", is_seed: bool = False) -> None:
        key = _norm_key(e.get("term", ""))
        if not key or len(key) < 2:
            return
        existing = merged.get(key)
        if existing is None:
            merged[key] = {
                "lore_id": "lore_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12],
                "term": e["term"].strip(),
                "aliases": list(dict.fromkeys(a.strip() for a in (e.get("aliases") or []) if a.strip())),
                "category": e["category"],
                "formal_ref": (e.get("formal_ref") or "").strip(),
                "summary": (e.get("summary") or "").strip(),
                "usage_hint": (e.get("usage_hint") or "").strip(),
                "confidence": "high" if is_seed or e.get("confidence") == "high" else "medium",
                "mentions": 3 if is_seed else 1,
                "is_core": 1 if e.get("is_core") else 0,
                "sources": [source_url] if source_url else [],
            }
        else:
            existing["mentions"] += 3 if is_seed else 1
            for a in e.get("aliases") or []:
                a = a.strip()
                if a and a != existing["term"] and a not in existing["aliases"]:
                    existing["aliases"].append(a)
            if is_seed or (len(e.get("summary") or "") > len(existing["summary"]) and e.get("confidence") == "high"):
                existing["summary"] = (e.get("summary") or existing["summary"]).strip()
            if (e.get("formal_ref") or "").strip() and (is_seed or not existing["formal_ref"]):
                existing["formal_ref"] = e["formal_ref"].strip()
            if (e.get("usage_hint") or "").strip() and (is_seed or not existing["usage_hint"]):
                existing["usage_hint"] = e["usage_hint"].strip()
            if is_seed or e.get("confidence") == "high":
                existing["confidence"] = "high"
            if e.get("is_core"):
                existing["is_core"] = 1
            if source_url and source_url not in existing["sources"] and len(existing["sources"]) < 5:
                existing["sources"].append(source_url)

    # 1. Load curated high-precision seed entries first (if provided)
    if seed_json and seed_json.exists():
        seeds = json.loads(seed_json.read_text(encoding="utf-8"))
        for e in seeds:
            add_entry(e, source_url=e.get("source") or "curated-railfan-seed", is_seed=True)

    # 2. Merge LLM-extracted entries from Bilibili corpus
    if raw_jsonl.exists():
        with raw_jsonl.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                url = rec.get("url") or ""
                for e in rec.get("entries") or []:
                    add_entry(e, source_url=url, is_seed=False)

    # 3. Write to SQLite dict.db
    conn = sqlite3.connect(str(db_path))
    conn.execute("DROP TABLE IF EXISTS rail_lore")
    conn.execute("""
        CREATE TABLE rail_lore (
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
        )
    """)
    conn.execute("CREATE INDEX idx_rail_lore_term ON rail_lore(term)")
    conn.execute("CREATE INDEX idx_rail_lore_cat ON rail_lore(category, mentions DESC)")

    rows = sorted(merged.values(), key=lambda x: (-x["is_core"], -x["mentions"], x["term"]))
    conn.executemany(
        """INSERT INTO rail_lore
           (lore_id, term, aliases, category, formal_ref, summary, usage_hint, confidence, mentions, is_core, sources)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                r["lore_id"], r["term"], json.dumps(r["aliases"], ensure_ascii=False),
                r["category"], r["formal_ref"], r["summary"], r["usage_hint"],
                r["confidence"], r["mentions"], r["is_core"], json.dumps(r["sources"], ensure_ascii=False),
            )
            for r in rows
        ],
    )
    conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        ("rail_lore_updated_at", datetime.now(timezone.utc).isoformat(timespec="seconds")),
    )
    conn.commit()
    stats = defaultdict(int)
    for r in rows:
        stats[r["category"]] += 1
    stats["total"] = len(rows)
    conn.close()
    return dict(stats)


async def run_extract(args: argparse.Namespace) -> None:
    base_url = os.environ.get("OPENAI_BASE_URL", "").strip()
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    model = os.environ.get("OPENAI_MODEL", "").strip()
    if not (base_url and api_key and model):
        raise SystemExit("ERROR: Set OPENAI_BASE_URL, OPENAI_API_KEY, OPENAI_MODEL env vars.")

    in_path = Path(args.input)
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    done_ids: set[str] = set()
    if out_path.exists():
        with out_path.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    try:
                        rec = json.loads(line)
                        if rec.get("ok") and rec.get("cv_id"):
                            done_ids.add(str(rec["cv_id"]))
                    except ValueError:
                        pass

    articles: list[dict[str, Any]] = []
    with in_path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            art = json.loads(line)
            if not art.get("fetch_ok"):
                continue
            cv_id = str(art.get("cv_id") or "")
            if cv_id in done_ids:
                continue
            articles.append(art)

    if args.limit > 0:
        articles = articles[: args.limit]
    print(f"[INFO] Pending articles: {len(articles)} (already done: {len(done_ids)}) | model={model} | concurrency={args.concurrency}", flush=True)

    sem = asyncio.Semaphore(args.concurrency)
    t0 = time.perf_counter()
    completed = 0
    total_entries = 0

    async with httpx.AsyncClient() as client:
        tasks = [
            asyncio.create_task(
                extract_one(client, sem, base_url, api_key, model, args.reasoning_effort, art, args.max_chars)
            )
            for art in articles
        ]
        with out_path.open("a", encoding="utf-8") as out_f:
            for fut in asyncio.as_completed(tasks):
                res = await fut
                completed += 1
                total_entries += len(res.get("entries") or [])
                out_f.write(json.dumps(res, ensure_ascii=False) + "\n")
                out_f.flush()
                if completed % 25 == 0 or completed == len(tasks):
                    elapsed = time.perf_counter() - t0
                    print(f"  [EXTRACT] {completed}/{len(tasks)} | entries={total_entries} | {elapsed:.1f}s", flush=True)

    if args.dict_db:
        seed = Path(args.seed_json) if args.seed_json else None
        stats = import_to_db(out_path, Path(args.dict_db), seed)
        print(f"[IMPORT] Imported rail_lore into {args.dict_db}: {stats}", flush=True)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", default="backend/data/bili_lore_articles.jsonl")
    p.add_argument("--output", default="backend/data/rail_lore_raw.jsonl")
    p.add_argument("--dict-db", default="backend/data/dict.db")
    p.add_argument("--seed-json", default="")
    p.add_argument("--concurrency", type=int, default=12)
    p.add_argument("--max-chars", type=int, default=4500)
    p.add_argument("--reasoning-effort", default="low")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--import-only", action="store_true")
    args = p.parse_args()
    if args.import_only:
        seed = Path(args.seed_json) if args.seed_json else None
        stats = import_to_db(Path(args.output), Path(args.dict_db), seed)
        print(f"[IMPORT] Imported rail_lore into {args.dict_db}: {stats}", flush=True)
    else:
        asyncio.run(run_extract(args))


if __name__ == "__main__":
    main()
