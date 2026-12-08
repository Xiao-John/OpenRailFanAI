#!/usr/bin/env python3
"""Full-DB resumable cross-model QA Audit + Auto-Repair using GLM-5.3-Flash (reasoning_effort=medium).

Reviews every unreviewed spot in `dict.db` (`photo_spot_clean`) against its original
`photo_spot_doc` article text, appending decisions (`keep` / `fix` / `drop`) to a
resumable JSONL log, then applies all verified fixes and drops atomically to `dict.db`.

Usage:
    export OPENAI_API_KEY="sk-..."
    python3 scripts/qa_repair_spots_glm.py --dict-db backend/data/dict.db --concurrency 16
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_spots_llm as cleaner  # noqa: E402

DEFAULT_BASE = "https://api.scnet.cn/api/llm/v1/chat/completions"
DEFAULT_MODEL = "GLM-5.3-Flash"

SYS_PROMPT = """你是铁路摄影机位数据质检与修复专家。请严格对照「原文」审查「已抽取机位JSON」，并输出修复决策。

决策规则（严禁编造原文未写内容）：
1. action="keep"：名称、城市、位置、关联站线、状态（active/fenced_or_closed/uncertain）均忠实于原文且确为拍车机位，无需改动。
2. action="fix"：确为拍车机位，但存在以下可修复问题之一：
   - 城市写错/张冠李戴（按原文纠正 city，不带“市”字）
   - 状态不准确（如原文明确已封网/拆迁/停运/废弃却标成 active，应改为 fenced_or_closed 或 uncertain；或机务段仍在运营却误标封网）
   - 漏抽了原文明确写出的关联火车站名（stations）或铁路线名（lines）
   - location_hint 或 access_and_safety 与原文略有偏差
   选择 fix 时，在 `patch` 对象中仅给出需要修改的字段（未改字段可省略）。
3. action="drop"：原文表明它根本不是拍车机位（例如纯运转记录、车次经停、拍飞机/普通景点打卡），或完全属于模型幻觉编造。

只输出合法 JSON 对象：
{
  "action": "keep | fix | drop",
  "reason": "简短说明（keep 可留空）",
  "patch": {
    "city": "",
    "status": "active | fenced_or_closed | uncertain",
    "location_hint": "",
    "stations": [],
    "lines": [],
    "access_and_safety": ""
  }
}"""


def extract_json(txt: str) -> dict:
    s = (txt or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    a, b = s.find("{"), s.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("no json object")
    return json.loads(s[a : b + 1])


async def review_one(
    cl: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    sp: dict,
    docs: dict[str, tuple[str, str]],
    *,
    base_url: str,
    headers: dict[str, str],
    model: str,
    effort: str,
) -> dict:
    title, body = docs[sp["url"]]
    compact = {
        "name": sp["name"],
        "city": sp["city"],
        "location_hint": sp["location_hint"],
        "stations": json.loads(sp["stations_json"]),
        "lines": json.loads(sp["lines_json"]),
        "status": sp["status"],
        "access_and_safety": sp["access_and_safety"],
        "lighting": sp["lighting"],
        "focal_length": sp["focal_length"],
    }
    user_msg = (
        f"【原文标题】{title}\n【原文】\n{body[:4200]}\n\n"
        f"【已抽取机位JSON】\n{json.dumps(compact, ensure_ascii=False)}"
    )
    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 1800,
        "reasoning_effort": effort,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYS_PROMPT},
            {"role": "user", "content": user_msg},
        ],
    }
    async with sem:
        for attempt in range(3):
            try:
                r = await cl.post(base_url, headers=headers, json=payload, timeout=90.0)
                r.raise_for_status()
                msg = r.json()["choices"][0]["message"]
                ct = msg.get("content") or ""
                rc_len = len(msg.get("reasoning_content") or "")
                res = extract_json(ct)
                action = str(res.get("action") or "keep").strip().lower()
                if action not in ("keep", "fix", "drop"):
                    action = "keep"
                return {
                    "spot_id": sp["spot_id"],
                    "name": sp["name"],
                    "city": sp["city"],
                    "confidence": sp["confidence"],
                    "status": sp["status"],
                    "action": action,
                    "reason": str(res.get("reason") or ""),
                    "patch": res.get("patch") if isinstance(res.get("patch"), dict) else {},
                    "reasoning_chars": rc_len,
                }
            except Exception as e:
                if attempt == 2:
                    return {
                        "spot_id": sp["spot_id"],
                        "name": sp["name"],
                        "city": sp["city"],
                        "confidence": sp["confidence"],
                        "status": sp["status"],
                        "action": "error",
                        "reason": str(e),
                        "patch": {},
                        "reasoning_chars": 0,
                    }
                await asyncio.sleep(2.5 * (attempt + 1))


async def run(args: argparse.Namespace) -> None:
    api_key = (args.api_key or os.environ.get("OPENAI_API_KEY") or "").strip()
    if not api_key:
        print("ERROR: 请设置 OPENAI_API_KEY", file=sys.stderr)
        sys.exit(1)

    db_path = Path(args.dict_db)
    log_path = Path(args.log)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    done_ids: set[str] = set()
    if log_path.exists():
        for ln in log_path.open("r", encoding="utf-8"):
            if not ln.strip():
                continue
            try:
                o = json.loads(ln)
                if o.get("spot_id") and o.get("action") in ("keep", "fix", "drop"):
                    done_ids.add(str(o["spot_id"]))
            except Exception:
                continue

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    docs = {
        r["url"]: (r["title"] or "", r["page_text"] or "")
        for r in conn.execute("SELECT url, title, page_text FROM photo_spot_doc")
    }
    all_spots = [dict(r) for r in conn.execute("SELECT * FROM photo_spot_clean")]
    conn.close()

    by_id = {s["spot_id"]: s for s in all_spots}
    queue = [s for s in all_spots if s["spot_id"] not in done_ids and s["url"] in docs]
    if args.limit > 0:
        queue = queue[: args.limit]

    print(
        f"[INFO] Total spots={len(all_spots)} | Already reviewed={len(done_ids)} | "
        f"Pending={len(queue)} | conc={args.concurrency} | effort={args.effort}",
        flush=True,
    )
    if not queue:
        print("[INFO] All spots already reviewed!")
        return

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    sem = asyncio.Semaphore(args.concurrency)
    t0 = time.perf_counter()
    new_results: list[dict] = []
    counts = collections.Counter()

    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=40, max_keepalive_connections=40)) as cl:
        tasks = [
            review_one(
                cl,
                sem,
                sp,
                docs,
                base_url=args.base_url,
                headers=headers,
                model=args.model,
                effort=args.effort,
            )
            for sp in queue
        ]
        with log_path.open("a", encoding="utf-8") as log_f:
            for idx, coro in enumerate(asyncio.as_completed(tasks), start=1):
                res = await coro
                new_results.append(res)
                counts[res["action"]] += 1
                log_f.write(json.dumps(res, ensure_ascii=False) + "\n")
                log_f.flush()
                if idx % 50 == 0 or idx == len(queue):
                    elapsed = time.perf_counter() - t0
                    print(
                        f"  [QA] {idx}/{len(queue)} ({elapsed:.0f}s) | "
                        f"keep={counts['keep']} fix={counts['fix']} drop={counts['drop']} err={counts['error']}",
                        flush=True,
                    )

    # Apply new fixes and drops atomically to dict.db
    known_stations, known_lines = cleaner.load_rail_entities(db_path)
    fixed_cnt = dropped_cnt = promoted_l2 = 0
    conn = sqlite3.connect(str(db_path))
    with conn:
        for r in new_results:
            sid = r["spot_id"]
            act = r["action"]
            if act == "drop":
                conn.execute("DELETE FROM photo_spot_clean WHERE spot_id = ?", (sid,))
                dropped_cnt += 1
            elif act == "fix" and sid in by_id:
                sp = by_id[sid]
                patch = r.get("patch") or {}
                city = str(patch.get("city") or sp["city"]).strip().rstrip("市")
                status = str(patch.get("status") or sp["status"]).strip()
                if status not in ("active", "fenced_or_closed", "uncertain"):
                    status = sp["status"]
                loc = str(
                    patch.get("location_hint") if patch.get("location_hint") is not None else sp["location_hint"]
                ).strip()
                safety = str(
                    patch.get("access_and_safety")
                    if patch.get("access_and_safety") is not None
                    else sp["access_and_safety"]
                ).strip()
                raw_st = (
                    patch.get("stations")
                    if isinstance(patch.get("stations"), list) and patch.get("stations")
                    else json.loads(sp["stations_json"])
                )
                raw_ln = (
                    patch.get("lines")
                    if isinstance(patch.get("lines"), list) and patch.get("lines")
                    else json.loads(sp["lines_json"])
                )
                norm_st = [str(x).strip().rstrip("站") for x in raw_st if str(x).strip()]
                norm_ln = [str(x).strip() for x in raw_ln if str(x).strip()]

                conf = sp["confidence"]
                has_known_st = any(s in known_stations for s in norm_st)
                has_known_ln = any(
                    ln in known_lines or (ln + "线") in known_lines or ln.replace("高铁", "高速线") in known_lines
                    for ln in norm_ln
                )
                if conf == "L3_needs_review" and len(loc) >= 4 and (has_known_st or has_known_ln):
                    conf = "L2_verified"
                    promoted_l2 += 1

                conn.execute(
                    """
                    UPDATE photo_spot_clean
                    SET city=?, status=?, location_hint=?, stations_json=?, lines_json=?,
                        access_and_safety=?, confidence=?
                    WHERE spot_id=?
                    """,
                    (
                        city,
                        status,
                        loc,
                        json.dumps(norm_st, ensure_ascii=False),
                        json.dumps(norm_ln, ensure_ascii=False),
                        safety,
                        conf,
                        sid,
                    ),
                )
                fixed_cnt += 1

        total_after = conn.execute("SELECT COUNT(*) FROM photo_spot_clean").fetchone()[0]
        cities_after = conn.execute("SELECT COUNT(DISTINCT city) FROM photo_spot_clean").fetchone()[0]
        by_conf = conn.execute("SELECT confidence, COUNT(*) FROM photo_spot_clean GROUP BY confidence").fetchall()
        by_status = conn.execute("SELECT status, COUNT(*) FROM photo_spot_clean GROUP BY status").fetchall()
    conn.execute("VACUUM")
    conn.close()

    print(
        f"[DONE] Reviewed {len(new_results)} spots in {time.perf_counter() - t0:.1f}s | "
        f"fixed={fixed_cnt} (promoted_to_L2={promoted_l2}), dropped={dropped_cnt}, err={counts['error']}"
    )
    print(
        f"[FINAL] photo_spot_clean={total_after} across {cities_after} cities | "
        f"conf={by_conf} | status={by_status} | dict.db={db_path.stat().st_size / 1e6:.2f} MB"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dict-db", default="backend/data/dict.db")
    parser.add_argument("--log", default="backend/data/glm_qa_repair_log.jsonl")
    parser.add_argument("--base-url", default=DEFAULT_BASE)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--api-key", default="")
    parser.add_argument("--concurrency", type=int, default=16)
    parser.add_argument("--effort", choices=("low", "medium", "high"), default="medium")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
