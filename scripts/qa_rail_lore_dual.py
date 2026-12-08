#!/usr/bin/env python3
"""Dual-model cross-QA and auto-repair for `dict.db` `rail_lore` table.

Runs two independent LLMs with medium thinking/reasoning enabled:
  - GLM (`GLM-5.3-Flash`, `reasoning_effort="medium"`)
  - MiMo (`mimo-v2.6-flash`, `thinking={"type": "enabled"}`, `reasoning_effort="medium"`)

Each model audits batches of 12 entries and returns per-entry verdicts:
  - `keep`: entry is accurate, clean, and relevant to Chinese railfan/railway domain
  - `repair`: entry has cross-talk (`formal_ref` mismatch), author/article phrasing
    ("文中/作者..."), bloated summary, or missing `is_core` flag -> provide clean fields
  - `delete`: entry is non-Chinese-railway noise (e.g. SNCF/CFC), generic slogan,
    meaningless fragment, or hallucinated/unverifiable nickname

Then `--merge` computes dual-model consensus and updates `dict.db` (`rail_lore`).
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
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
    "emu_nickname",
    "loco_nickname",
    "bureau_depot",
    "railfan_slang",
    "rail_basics",
    "rail_meme",
)

CORE_STATIC_TERMS = frozenset({
    "蓝暖男", "金凤凰", "红神龙", "飞龙", "黑凤凰", "黑神龙", "智能复兴号", "绿巨人", "垃圾桶", "桶子",
    "蓝海豚", "蓝妹妹", "兔子", "小白兔", "大白鲨", "冰棍", "猪头", "大眼仔", "驴", "小驴", "胖头鱼",
    "海豚", "青蛙", "大眼蛙", "马桶", "黄医生", "烧火棍", "大橘子", "橘子", "熊猫", "大白猪", "西瓜",
    "老东风", "韶山", "筷子", "刷绿", "国槐绿", "运转", "刷车", "签车", "套跑", "立折", "重联", "解编",
    "回库", "本务", "补机", "机车换挂", "待避", "越行", "机外停车", "电分相", "中性区", "拍车", "守车",
    "蹲车", "顺光", "逆光", "大逆光", "跨局", "管内", "临客", "高峰线", "周末线", "CTCS-2", "CTCS-3",
})

QA_SYSTEM_PROMPT = """你是资深中国铁路车迷兼专业铁路知识库总编。请严格审查以下 `rail_lore` 词条批次，对每条给出 `keep` / `repair` / `delete` 裁决。

审查标准：
1. **delete（直接删除）**：
   - 非中国铁路或与国内车迷无关的冷门国外机构/线路（如法国 SNCF、科西嘉 CFC 等）；
   - 泛泛政治口号、非铁路专有常识、纯文章个人经历碎片（无通用知识价值）；
   - 明显编造或无法核实的外号/黑话，或与已有标准词条完全重复的无意义变体。
2. **repair（修复提纯）**：
   - `formal_ref` 串台或错误（例如 `水表` 被错误关联到 `CR400AF卧铺动车组`，应改为空串 `""`；或型号写错）；
   - `summary` / `usage_hint` 带有“文中提到”“作者在小坪拍车时”“本文”等文章视角废话，必须改写为客观、精炼、地道的词典释义（<=90字）；
   - `category` 分类不准（必须在 `emu_nickname | loco_nickname | bureau_depot | railfan_slang | rail_basics | rail_meme` 之中）；
   - 存在明显事实错误（如编组数、最高运营速度、路局归属错误）必须纠正。
3. **keep（通过）**：准确、客观、精炼、有价值，无需修改。

请严格按以下 JSON 格式输出（只输出 JSON，不要 markdown 围栏或多余解释）：
{
  "results": [
    {
      "lore_id": "原 lore_id",
      "verdict": "keep | repair | delete",
      "reason": "简短原因（<=25字）",
      "repaired": {
        "term": "仅 verdict=repair 时填写（可保持原词）",
        "aliases": ["仅 repair 时填写"],
        "category": "仅 repair 时填写",
        "formal_ref": "仅 repair 时填写（无明确正式对应则空串）",
        "summary": "仅 repair 时填写，客观精炼<=90字",
        "usage_hint": "仅 repair 时填写，<=60字"
      }
    }
  ]
}"""

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n```\s*$", re.S | re.I)


def _parse_json(raw: str) -> dict[str, Any] | None:
    s = (raw or "").strip()
    m = _FENCE_RE.match(s)
    if m:
        s = m.group(1).strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        a, b = s.find("{"), s.rfind("}")
        if a >= 0 and b > a:
            try:
                obj = json.loads(s[a : b + 1])
                return obj if isinstance(obj, dict) else None
            except ValueError:
                return None
    return None


def _load_entries(db_path: Path) -> list[dict[str, Any]]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT lore_id, term, aliases, category, formal_ref, summary, usage_hint, "
        "confidence, mentions, is_core, sources FROM rail_lore ORDER BY mentions DESC, lore_id"
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        out.append({
            "lore_id": r["lore_id"],
            "term": r["term"],
            "aliases": json.loads(r["aliases"] or "[]"),
            "category": r["category"],
            "formal_ref": r["formal_ref"] or "",
            "summary": r["summary"] or "",
            "usage_hint": r["usage_hint"] or "",
            "confidence": r["confidence"] or "medium",
            "mentions": int(r["mentions"] or 1),
            "is_core": int(r["is_core"] or 0),
            "sources": json.loads(r["sources"] or "[]"),
        })
    return out


async def audit_batch(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    batch_idx: int,
    batch: list[dict[str, Any]],
) -> dict[str, Any]:
    slim = [
        {
            "lore_id": e["lore_id"],
            "term": e["term"],
            "aliases": e["aliases"],
            "category": e["category"],
            "formal_ref": e["formal_ref"],
            "summary": e["summary"],
            "usage_hint": e["usage_hint"],
        }
        for e in batch
    ]
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": QA_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(slim, ensure_ascii=False)},
        ],
        "temperature": 0.1,
        "max_tokens": 12000,
    }
    if provider == "mimo":
        payload["thinking"] = {"type": "enabled"}
        payload["reasoning_effort"] = "medium"
    else:
        payload["reasoning_effort"] = "medium"

    async with sem:
        for attempt in range(3):
            try:
                r = await client.post(
                    f"{base_url.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=payload,
                    timeout=120.0,
                )
                if r.status_code == 429 or r.status_code >= 500:
                    await asyncio.sleep(2 ** (attempt + 1))
                    continue
                if r.status_code == 400 and provider == "mimo" and "reasoning_effort" in payload:
                    # Fallback if MiMo endpoint only accepts thinking.type=enabled
                    payload.pop("reasoning_effort", None)
                    continue
                r.raise_for_status()
                data = r.json()
                content = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
                parsed = _parse_json(content)
                results = parsed.get("results") if parsed and isinstance(parsed.get("results"), list) else []
                return {"batch_idx": batch_idx, "provider": provider, "model": model, "ok": bool(results), "results": results}
            except Exception as exc:
                if attempt == 2:
                    return {"batch_idx": batch_idx, "provider": provider, "model": model, "ok": False, "error": f"{type(exc).__name__}: {exc}", "results": []}
                await asyncio.sleep(2 * (attempt + 1))
    return {"batch_idx": batch_idx, "provider": provider, "model": model, "ok": False, "results": []}


async def run_provider(args: argparse.Namespace) -> None:
    entries = _load_entries(Path(args.dict_db))
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done_ids = set(_load_verdicts(out_path).keys())
    remaining = [e for e in entries if e["lore_id"] not in done_ids]
    batches = [remaining[i : i + args.batch_size] for i in range(0, len(remaining), args.batch_size)]

    if args.provider == "mimo":
        base_url = os.environ.get("MIMO_BASE_URL", "https://api.xiaomimimo.com/v1").strip()
        api_key = os.environ.get("MIMO_API_KEY", "").strip()
        model = os.environ.get("MIMO_MODEL", "mimo-v2.6-flash").strip()
    else:
        base_url = os.environ.get("OPENAI_BASE_URL", "").strip()
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        model = os.environ.get("OPENAI_MODEL", "GLM-5.3-Flash").strip()

    if not (base_url and api_key and model):
        raise SystemExit(f"ERROR: Missing API config for provider={args.provider}")

    pending = list(enumerate(batches))
    print(f"[QA-{args.provider.upper()}] Total entries={len(entries)} | already_audited={len(done_ids)} | remaining={len(remaining)} ({len(pending)} batches of {args.batch_size}) | model={model} | medium thinking | concurrency={args.concurrency}", flush=True)

    sem = asyncio.Semaphore(args.concurrency)
    t0 = time.perf_counter()
    done = 0
    counts = Counter()

    async with httpx.AsyncClient() as client:
        tasks = [
            asyncio.create_task(audit_batch(client, sem, args.provider, base_url, api_key, model, idx, batch))
            for idx, batch in pending
        ]
        with out_path.open("a", encoding="utf-8") as out_f:
            for fut in asyncio.as_completed(tasks):
                res = await fut
                done += 1
                for item in res.get("results") or []:
                    counts[item.get("verdict", "unknown")] += 1
                out_f.write(json.dumps(res, ensure_ascii=False) + "\n")
                out_f.flush()
                if done % 10 == 0 or done == len(tasks):
                    print(f"  [QA-{args.provider.upper()}] {done}/{len(tasks)} batches | {dict(counts)} | {time.perf_counter()-t0:.1f}s", flush=True)


def _load_verdicts(path: Path) -> dict[str, dict[str, Any]]:
    verdicts: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return verdicts
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            rec = json.loads(line)
            for item in rec.get("results") or []:
                lid = str(item.get("lore_id") or "").strip()
                if lid:
                    verdicts[lid] = item
    return verdicts


def _apply_repair(base: dict[str, Any], rep: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    if not isinstance(rep, dict):
        return out
    term = str(rep.get("term") or "").strip()
    if term and len(term) <= 32:
        out["term"] = term
    if isinstance(rep.get("aliases"), list):
        out["aliases"] = [str(a).strip() for a in rep["aliases"] if isinstance(a, str) and str(a).strip() and str(a).strip() != out["term"]][:8]
    cat = str(rep.get("category") or "").strip()
    if cat in CATEGORIES:
        out["category"] = cat
    if "formal_ref" in rep and isinstance(rep["formal_ref"], str):
        out["formal_ref"] = rep["formal_ref"].strip()[:80]
    summary = str(rep.get("summary") or "").strip()
    if summary:
        out["summary"] = summary[:220]
    if "usage_hint" in rep and isinstance(rep["usage_hint"], str):
        out["usage_hint"] = rep["usage_hint"].strip()[:140]
    out["confidence"] = "high"
    return out


def merge_and_apply(db_path: Path, glm_path: Path, mimo_path: Path) -> None:
    entries = _load_entries(db_path)
    glm_v = _load_verdicts(glm_path)
    mimo_v = _load_verdicts(mimo_path)
    print(f"[MERGE] Loaded entries={len(entries)} | GLM verdicts={len(glm_v)} | MiMo verdicts={len(mimo_v)}", flush=True)

    kept_rows: list[dict[str, Any]] = []
    stats = Counter()
    for e in entries:
        lid = e["lore_id"]
        gv = glm_v.get(lid)
        mv = mimo_v.get(lid)
        g_act = (gv or {}).get("verdict", "keep")
        m_act = (mv or {}).get("verdict", "keep")

        # High-purity consensus rule:
        # - Both delete -> delete
        # - One delete and the other repair/missing -> delete (clearly noisy)
        # - One delete and the other keep -> delete if foreign/noise or low mentions (mentions <= 1), else keep/repair
        if g_act == "delete" and m_act == "delete":
            stats["deleted_consensus"] += 1
            continue
        if (g_act == "delete" or m_act == "delete") and (g_act != "keep" or m_act != "keep" or e["mentions"] <= 1):
            stats["deleted_single_low_mention"] += 1
            continue

        updated = dict(e)
        if g_act == "repair" and m_act == "repair":
            # Apply GLM first, then prefer MiMo's repair if concise & non-empty
            updated = _apply_repair(updated, gv.get("repaired") or {})
            updated = _apply_repair(updated, mv.get("repaired") or {})
            stats["repaired_both"] += 1
        elif g_act == "repair":
            updated = _apply_repair(updated, gv.get("repaired") or {})
            stats["repaired_glm"] += 1
        elif m_act == "repair":
            updated = _apply_repair(updated, mv.get("repaired") or {})
            stats["repaired_mimo"] += 1
        else:
            updated["confidence"] = "high"
            stats["kept_clean"] += 1

        # Stamp is_core for terms already embedded in static Layer-1 rail_lore.md
        if updated["term"] in CORE_STATIC_TERMS:
            updated["is_core"] = 1
        kept_rows.append(updated)

    # Deduplicate again in case repair normalized two terms to the same name
    dedup: dict[str, dict[str, Any]] = {}
    for r in kept_rows:
        key = re.sub(r"[\s\-_·・()（）]+", "", r["term"]).lower()
        if key not in dedup or r["mentions"] > dedup[key]["mentions"]:
            dedup[key] = r
    final_rows = sorted(dedup.values(), key=lambda x: (-x["is_core"], -x["mentions"], x["term"]))

    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM rail_lore")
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
            for r in final_rows
        ],
    )
    conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        ("rail_lore_qa_at", datetime.now(timezone.utc).isoformat(timespec="seconds")),
    )
    conn.commit()
    cat_counts = Counter(r["category"] for r in final_rows)
    conn.close()
    print(f"[MERGE DONE] Final rail_lore={len(final_rows)} (from {len(entries)}) | stats={dict(stats)} | cats={dict(cat_counts)}", flush=True)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--provider", choices=["glm", "mimo", "merge"], required=True)
    p.add_argument("--dict-db", default="backend/data/dict.db")
    p.add_argument("--output", default="")
    p.add_argument("--glm-file", default="backend/data/rail_lore_qa_glm.jsonl")
    p.add_argument("--mimo-file", default="backend/data/rail_lore_qa_mimo.jsonl")
    p.add_argument("--batch-size", type=int, default=12)
    p.add_argument("--concurrency", type=int, default=16)
    args = p.parse_args()
    if args.provider == "merge":
        merge_and_apply(Path(args.dict_db), Path(args.glm_file), Path(args.mimo_file))
    else:
        if not args.output:
            args.output = args.glm_file if args.provider == "glm" else args.mimo_file
        asyncio.run(run_provider(args))


if __name__ == "__main__":
    main()
