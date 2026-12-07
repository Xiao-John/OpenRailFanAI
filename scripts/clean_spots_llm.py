#!/usr/bin/env python3
"""Batch-clean Bilibili plain-text railfan articles into structured photo-spot JSONL
using any cheap OpenAI-compatible LLM API, with deterministic anti-hallucination
evidence checking and local dict.db railway-entity cross-verification.

Usage:
    export OPENAI_BASE_URL="https://api.deepseek.com/v1"
    export OPENAI_API_KEY="sk-..."
    export OPENAI_MODEL="deepseek-chat"

    python3 scripts/clean_spots_llm.py \\
        --input data/bili_articles.jsonl \\
        --output data/bili_spots_cleaned.jsonl \\
        --dict-db backend/data/dict.db \\
        --concurrency 5
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

import httpx

SYSTEM_PROMPT = """你是铁路摄影机位数据清洗助手。你的任务是从一篇 B站铁路专栏纯文本中，严格按原文抽取具体的拍车机位信息。

严格规则（防幻觉红线）：
1. 只能抽取**原文明确写出的信息**，严禁根据常识补全、推测或编造原文没写的地铁口、距离、焦段、车次或封网状态。
2. 原文未提及的字段必须留空字符串 "" 或空数组 []。
3. 每个机位必须附带 1–3 条 `evidence`：直接从原文**逐字复制**的关键原句片段（每条 10–80 字），用于程序自动核验。
4. 如果文章不是机位分享（如纯游记、新闻、运转记录、教程、吐槽且不含具体拍车地点），设置 `is_spot_article: false` 且 `spots: []`。
5. 如果原文明确提到某机位已封网/拆迁/禁止进入，`status` 设为 `"fenced_or_closed"`，并在 `access_and_safety` 中写明原文说明。
6. 思考过程必须极其简短（不超过 150 字要点，只核对机位数量、站线归属与是否封网，禁止逐字复述原文），随后直接输出合法 JSON 对象。

输出必须是合法 JSON 对象，结构如下：
{
  "is_spot_article": true,
  "reject_reason": "",
  "spots": [
    {
      "name": "机位名称（如：万芳桥、莲花桥）",
      "city": "所在城市（如：北京，不带“市”字）",
      "location_hint": "原文中的具体位置/导航点/地铁公交方式",
      "stations": ["原文提及的关联火车站名（不带“站”字）"],
      "lines": ["原文提及的关联铁路线名（如：京沪线、京广高速线）"],
      "subjects": ["原文提及的可拍车型/车次类型（如：复兴号、普速绿皮、货车）"],
      "lighting": "原文提及的顺逆光/推荐拍摄时段",
      "focal_length": "原文提及的推荐焦段",
      "access_and_safety": "原文提及的交通、遮挡、安全或封网提示",
      "status": "active | fenced_or_closed | uncertain",
      "evidence": ["从原文逐字复制的关键片段1"]
    }
  ]
}"""

_NORM_RE = re.compile(r"[\s,，。、；;：:！!？?\"'“”‘’（）()【】\[\]—\-·]+")


def _norm_for_match(s: str) -> str:
    return _NORM_RE.sub("", (s or "").lower())


def load_rail_entities(dict_db: Path) -> tuple[set[str], set[str]]:
    """Load authoritative station names & railway line names from dict.db."""
    stations: set[str] = set()
    lines: set[str] = set()
    if not dict_db.exists():
        return stations, lines
    conn = sqlite3.connect(f"file:{dict_db}?mode=ro", uri=True)
    try:
        for tbl, col in (("g_stop", "name"), ("station_profile", "station")):
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
            ).fetchone():
                for (name,) in conn.execute(f"SELECT {col} FROM {tbl} WHERE {col} IS NOT NULL"):
                    s = str(name).strip()
                    if s:
                        stations.add(s)
                        if len(s) > 1 and s.endswith("站"):
                            stations.add(s[:-1])
        for tbl, col in (("line_station", "line"), ("line_master", "line")):
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
            ).fetchone():
                for (name,) in conn.execute(f"SELECT DISTINCT {col} FROM {tbl} WHERE {col} IS NOT NULL"):
                    s = str(name).strip()
                    if s:
                        lines.add(s)
    finally:
        conn.close()
    return stations, lines


def verify_spot(spot: dict, raw_text: str, known_stations: set[str], known_lines: set[str]) -> dict:
    """Deterministic post-validation: verify verbatim evidence & cross-check rail entities."""
    norm_raw = _norm_for_match(raw_text)
    evidences = [str(e).strip() for e in (spot.get("evidence") or []) if str(e).strip()]
    verified_ev: list[str] = []
    for ev in evidences:
        nev = _norm_for_match(ev)
        if len(nev) >= 6 and nev in norm_raw:
            verified_ev.append(ev)

    raw_stations = [str(x).strip().rstrip("站") for x in (spot.get("stations") or []) if str(x).strip()]
    verified_stations = [s for s in raw_stations if s in known_stations]

    raw_lines = [str(x).strip() for x in (spot.get("lines") or []) if str(x).strip()]
    verified_lines: list[str] = []
    for ln in raw_lines:
        if ln in known_lines or (ln + "线") in known_lines or ln.replace("高铁", "高速线") in known_lines:
            verified_lines.append(ln)

    has_loc = len(str(spot.get("location_hint") or "").strip()) >= 4
    has_name = len(str(spot.get("name") or "").strip()) >= 2
    ev_ok = len(verified_ev) > 0

    if ev_ok and has_name and has_loc and (verified_stations or verified_lines):
        confidence = "L2_verified"
    elif ev_ok and has_name:
        confidence = "L3_needs_review"
    else:
        confidence = "L4_unverified"

    return {
        **spot,
        "stations": raw_stations,
        "lines": raw_lines,
        "verified_stations": verified_stations,
        "verified_lines": verified_lines,
        "verified_evidence": verified_ev,
        "evidence_verified": ev_ok,
        "confidence": confidence,
    }


def _extract_json_obj(content: str) -> dict:
    s = (content or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("LLM 响应不含 JSON 对象")
    return json.loads(s[start : end + 1])


async def clean_one(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    article: dict,
    *,
    base_url: str,
    api_key: str,
    model: str,
    max_chars: int,
    reasoning_effort: str,
    known_stations: set[str],
    known_lines: set[str],
) -> tuple[dict, int, int]:
    title = str(article.get("title") or "").strip()
    scope = str(article.get("scope") or "").strip()
    pub = str(article.get("pub_time") or "").strip()
    body = str(article.get("text") or "").strip()
    full_source = f"标题：{title}\n城市线索：{scope}\n发布日期：{pub}\n正文：\n{body[:max_chars]}"

    payload: dict = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 3000,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": full_source},
        ],
    }
    if reasoning_effort == "none":
        payload["enable_thinking"] = False
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    elif reasoning_effort in ("low", "medium", "high"):
        payload["reasoning_effort"] = reasoning_effort
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    async with sem:
        last_err = ""
        for attempt in range(3):
            try:
                resp = await client.post(
                    f"{base_url.rstrip('/')}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=90.0,
                )
                if resp.status_code in (400, 422):
                    err_txt = resp.text
                    changed = False
                    if "response_format" in err_txt and "response_format" in payload:
                        payload.pop("response_format", None)
                        changed = True
                    if "reasoning_effort" in err_txt and "reasoning_effort" in payload:
                        payload.pop("reasoning_effort", None)
                        changed = True
                    if ("enable_thinking" in err_txt or "chat_template_kwargs" in err_txt) and "enable_thinking" in payload:
                        payload.pop("enable_thinking", None)
                        payload.pop("chat_template_kwargs", None)
                        changed = True
                    if changed:
                        continue
                resp.raise_for_status()
                data = resp.json()
                usage = data.get("usage") or {}
                ptok = int(usage.get("prompt_tokens") or 0)
                ctok = int(usage.get("completion_tokens") or 0)
                content = data["choices"][0]["message"]["content"]
                parsed = _extract_json_obj(content)

                raw_spots = parsed.get("spots") if isinstance(parsed.get("spots"), list) else []
                verified_spots = [
                    verify_spot(sp, f"{title}\n{body}", known_stations, known_lines)
                    for sp in raw_spots
                    if isinstance(sp, dict)
                ]
                out = {
                    "cv_id": article.get("cv_id"),
                    "url": article.get("url"),
                    "title": title,
                    "scope": scope,
                    "pub_time": pub,
                    "is_spot_article": bool(parsed.get("is_spot_article")) and len(verified_spots) > 0,
                    "reject_reason": str(parsed.get("reject_reason") or ""),
                    "spots": verified_spots,
                    "model": model,
                    "cleaned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
                return out, ptok, ctok
            except Exception as exc:
                last_err = str(exc)
                await asyncio.sleep(2 * (attempt + 1))

    return (
        {
            "cv_id": article.get("cv_id"),
            "url": article.get("url"),
            "title": title,
            "scope": scope,
            "pub_time": pub,
            "is_spot_article": False,
            "reject_reason": f"llm_error: {last_err}",
            "spots": [],
            "model": model,
            "cleaned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        0,
        0,
    )


async def run(args: argparse.Namespace) -> None:
    in_path = Path(args.input)
    out_path = Path(args.output)
    if not in_path.exists():
        print(f"ERROR: input JSONL not found: {in_path}", file=sys.stderr)
        sys.exit(1)

    base_url = args.base_url or os.environ.get("OPENAI_BASE_URL", "").strip()
    api_key = args.api_key or os.environ.get("OPENAI_API_KEY", "").strip()
    model = args.model or os.environ.get("OPENAI_MODEL", "").strip()
    if not base_url or not api_key or not model:
        print(
            "ERROR: 请设置 OPENAI_BASE_URL / OPENAI_API_KEY / OPENAI_MODEL（或通过命令行参数传入）。",
            file=sys.stderr,
        )
        sys.exit(1)

    known_stations, known_lines = load_rail_entities(Path(args.dict_db))
    print(f"[INFO] Loaded dict.db entities: {len(known_stations):,} stations, {len(known_lines):,} lines")

    done_ids: set[int] = set()
    if out_path.exists():
        with out_path.open("r", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    obj = json.loads(ln)
                    if obj.get("cv_id") is not None and not str(obj.get("reject_reason", "")).startswith("llm_error:"):
                        done_ids.add(int(obj["cv_id"]))
                except Exception:
                    continue

    queue: list[dict] = []
    with in_path.open("r", encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except Exception:
                continue
            if not obj.get("fetch_ok", True):
                continue
            if len(str(obj.get("text") or "")) < args.min_chars:
                continue
            if obj.get("cv_id") is not None and int(obj["cv_id"]) in done_ids:
                continue
            queue.append(obj)

    if args.limit > 0:
        queue = queue[: args.limit]
    print(f"[INFO] Pending articles to clean: {len(queue)} (already done: {len(done_ids)}) | model={model}")
    if not queue:
        return

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(max(1, args.concurrency))
    total_ptok = 0
    total_ctok = 0
    l2_total = 0
    l3_total = 0

    async with httpx.AsyncClient() as client:
        tasks = [
            clean_one(
                client,
                sem,
                art,
                base_url=base_url,
                api_key=api_key,
                model=model,
                max_chars=args.max_chars,
                reasoning_effort=args.reasoning_effort,
                known_stations=known_stations,
                known_lines=known_lines,
            )
            for art in queue
        ]
        with out_path.open("a", encoding="utf-8") as out_f:
            for idx, coro in enumerate(asyncio.as_completed(tasks), start=1):
                res, ptok, ctok = await coro
                total_ptok += ptok
                total_ctok += ctok
                for sp in res.get("spots") or []:
                    if sp.get("confidence") == "L2_verified":
                        l2_total += 1
                    elif sp.get("confidence") == "L3_needs_review":
                        l3_total += 1
                out_f.write(json.dumps(res, ensure_ascii=False) + "\n")
                out_f.flush()
                if idx % 10 == 0 or idx == len(queue):
                    print(
                        f"  [CLEAN] {idx}/{len(queue)} | L2={l2_total} L3={l3_total} | "
                        f"tokens: in={total_ptok:,} out={total_ctok:,}"
                    )

    print(
        f"[DONE] Cleaned {len(queue)} articles -> {out_path} | "
        f"L2_verified={l2_total}, L3_needs_review={l3_total} | "
        f"total tokens: prompt={total_ptok:,}, completion={total_ctok:,}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="data/bili_articles.jsonl", help="Raw crawled Bilibili JSONL")
    parser.add_argument("--output", default="data/bili_spots_cleaned.jsonl", help="Cleaned spots JSONL (resumable)")
    parser.add_argument("--dict-db", default="backend/data/dict.db", help="Path to dict.db for entity verification")
    parser.add_argument("--base-url", default="", help="OpenAI-compatible base URL (or env OPENAI_BASE_URL)")
    parser.add_argument("--api-key", default="", help="API key (or env OPENAI_API_KEY)")
    parser.add_argument("--model", default="", help="Model name (or env OPENAI_MODEL)")
    parser.add_argument("--concurrency", type=int, default=5, help="Concurrent LLM requests (default: 5)")
    parser.add_argument("--max-chars", type=int, default=6000, help="Max article chars sent to LLM (default: 6000)")
    parser.add_argument("--min-chars", type=int, default=80, help="Skip articles shorter than N chars")
    parser.add_argument("--limit", type=int, default=0, help="Limit articles to process (0 = all)")
    parser.add_argument(
        "--reasoning-effort",
        choices=("none", "low", "medium", "high"),
        default="low",
        help="Bounded reasoning effort (default: low — best L2 accuracy without overthinking)",
    )
    args = parser.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
