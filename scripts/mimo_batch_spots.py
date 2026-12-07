#!/usr/bin/env python3
"""Submit, monitor, and collect Xiaomi MiMo Cloud Batch API jobs for Bilibili photo-spot cleaning.

Docs: https://mimo.mi.com/docs/zh-CN/api/guidance/batch
Endpoint: https://batch-api-cn.xiaomimimo.com/v1 (50% discount vs real-time API)

Usage:
    export MIMO_API_KEY="sk-..."

    # 1. Build JSONL, upload, and submit cloud batch job (runs overnight in Xiaomi cloud)
    python3 scripts/mimo_batch_spots.py submit

    # 2. Check job progress
    python3 scripts/mimo_batch_spots.py status

    # 3. Download output, run verbatim evidence & dict.db verification, merge into bili_spots_cleaned.jsonl
    python3 scripts/mimo_batch_spots.py collect
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_spots_llm as cleaner  # noqa: E402

BATCH_BASE_URL = "https://batch-api-cn.xiaomimimo.com/v1"
DEFAULT_MODEL = "mimo-v2.6-flash"

SPOT_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "photo_spots",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "is_spot_article": {"type": "boolean"},
                "reject_reason": {"type": "string"},
                "spots": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "city": {"type": "string"},
                            "location_hint": {"type": "string"},
                            "stations": {"type": "array", "items": {"type": "string"}},
                            "lines": {"type": "array", "items": {"type": "string"}},
                            "subjects": {"type": "array", "items": {"type": "string"}},
                            "lighting": {"type": "string"},
                            "focal_length": {"type": "string"},
                            "access_and_safety": {"type": "string"},
                            "status": {
                                "type": "string",
                                "enum": ["active", "fenced_or_closed", "uncertain"],
                            },
                            "evidence": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": [
                            "name",
                            "city",
                            "location_hint",
                            "stations",
                            "lines",
                            "subjects",
                            "lighting",
                            "focal_length",
                            "access_and_safety",
                            "status",
                            "evidence",
                        ],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["is_spot_article", "reject_reason", "spots"],
            "additionalProperties": False,
        },
    },
}


def _api_key(args: argparse.Namespace) -> str:
    key = (args.api_key or os.environ.get("MIMO_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
    if not key:
        print("ERROR: 请设置环境变量 MIMO_API_KEY（或传入 --api-key）。", file=sys.stderr)
        sys.exit(1)
    return key


def _load_raw_articles(raw_path: Path, min_chars: int = 80) -> dict[int, dict]:
    articles: dict[int, dict] = {}
    with raw_path.open("r", encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            try:
                o = json.loads(ln)
            except Exception:
                continue
            cid = o.get("cv_id")
            if cid is not None and o.get("fetch_ok") and len(str(o.get("text") or "")) >= min_chars:
                articles[int(cid)] = o
    return articles


def _load_cleaned_ids(cleaned_path: Path) -> set[int]:
    done: set[int] = set()
    if not cleaned_path.exists():
        return done
    with cleaned_path.open("r", encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            try:
                o = json.loads(ln)
            except Exception:
                continue
            if o.get("cv_id") is not None and not str(o.get("reject_reason", "")).startswith("llm_error:"):
                done.add(int(o["cv_id"]))
    return done


def cmd_submit(args: argparse.Namespace) -> None:
    key = _api_key(args)
    raw_path = Path(args.raw)
    cleaned_path = Path(args.cleaned)
    batch_in = Path(args.batch_input)
    job_meta = Path(args.job_meta)

    raw_articles = _load_raw_articles(raw_path, min_chars=args.min_chars)
    done_ids = _load_cleaned_ids(cleaned_path)
    pending = [raw_articles[cid] for cid in sorted(raw_articles) if cid not in done_ids]
    if args.limit > 0:
        pending = pending[: args.limit]
    if not pending:
        print("[INFO] 没有待清洗的新文章，无需提交批处理。")
        return

    batch_in.parent.mkdir(parents=True, exist_ok=True)
    with batch_in.open("w", encoding="utf-8") as f:
        for art in pending:
            title = str(art.get("title") or "").strip()
            scope = str(art.get("scope") or "").strip()
            pub = str(art.get("pub_time") or "").strip()
            body = str(art.get("text") or "").strip()[: args.max_chars]
            user_msg = f"标题：{title}\n城市线索：{scope}\n发布日期：{pub}\n正文：\n{body}"
            body_obj = {
                "model": args.model,
                "temperature": 0.0,
                "max_tokens": args.max_tokens,
                "response_format": SPOT_RESPONSE_FORMAT,
                "messages": [
                    {"role": "system", "content": cleaner.SYSTEM_PROMPT},
                    {"role": "user", "content": user_msg},
                ],
            }
            if args.thinking == "disabled":
                body_obj["thinking"] = {"type": "disabled"}
            elif args.thinking == "enabled":
                body_obj["thinking"] = {"type": "enabled"}
            line_obj = {
                "custom_id": f"cv_{art['cv_id']}",
                "method": "POST",
                "url": "/v1/chat/completions",
                "body": body_obj,
            }
            f.write(json.dumps(line_obj, ensure_ascii=False) + "\n")

    size_mb = batch_in.stat().st_size / 1e6
    print(f"[1/3] Built {batch_in} ({len(pending):,} requests, {size_mb:.2f} MB)")

    headers = {"Authorization": f"Bearer {key}"}
    with httpx.Client(timeout=180.0) as cl:
        if args.input_file_id:
            file_id = args.input_file_id
            print(f"[2/3] Reusing uploaded file_id={file_id}")
        else:
            print(f"[2/3] Uploading to {BATCH_BASE_URL}/files ...")
            with batch_in.open("rb") as fh:
                up = cl.post(
                    f"{BATCH_BASE_URL}/files",
                    headers=headers,
                    data={"purpose": "batch"},
                    files={"file": (batch_in.name, fh, "application/jsonl")},
                )
            if up.status_code != 200:
                print(f"ERROR upload HTTP {up.status_code}: {up.text}", file=sys.stderr)
                sys.exit(1)
            file_obj = up.json()
            file_id = file_obj["id"]
            print(f"      Uploaded file_id={file_id}")

        job_name = args.name or f"openrailfanai-bili-spots-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M')}"
        print(f"[3/3] Creating cloud batch job name={job_name} ({args.model}, window={args.window})...")
        cr = cl.post(
            f"{BATCH_BASE_URL}/batches",
            headers={**headers, "Content-Type": "application/json"},
            json={
                "name": job_name,
                "input_file_id": file_id,
                "endpoint": "/v1/chat/completions",
                "completion_window": args.window,
                "metadata": {
                    "project": "OpenRailFanAI",
                    "task": "bilibili_photo_spots",
                    "count": str(len(pending)),
                },
            },
        )
        if cr.status_code not in (200, 201):
            print(f"ERROR create batch HTTP {cr.status_code}: {cr.text}", file=sys.stderr)
            sys.exit(1)
        batch_obj = cr.json()

    record = {
        "batch_id": batch_obj["id"],
        "input_file_id": file_id,
        "model": args.model,
        "count": len(pending),
        "status": batch_obj.get("status"),
        "submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "raw_response": batch_obj,
    }
    job_meta.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] Cloud batch submitted! batch_id={batch_obj['id']} | status={batch_obj.get('status')} | saved -> {job_meta}")


def cmd_status(args: argparse.Namespace) -> None:
    key = _api_key(args)
    job_meta = Path(args.job_meta)
    batch_id = args.batch_id
    if not batch_id:
        if not job_meta.exists():
            print(f"ERROR: 未指定 --batch-id 且找不到 {job_meta}", file=sys.stderr)
            sys.exit(1)
        batch_id = json.loads(job_meta.read_text(encoding="utf-8"))["batch_id"]

    with httpx.Client(timeout=30.0) as cl:
        r = cl.get(f"{BATCH_BASE_URL}/batches/{batch_id}", headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        obj = r.json()
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_collect(args: argparse.Namespace) -> None:
    key = _api_key(args)
    job_meta = Path(args.job_meta)
    batch_id = args.batch_id or json.loads(job_meta.read_text(encoding="utf-8"))["batch_id"]
    raw_articles = _load_raw_articles(Path(args.raw), min_chars=args.min_chars)
    known_stations, known_lines = cleaner.load_rail_entities(Path(args.dict_db))

    headers = {"Authorization": f"Bearer {key}"}
    with httpx.Client(timeout=180.0) as cl:
        info = cl.get(f"{BATCH_BASE_URL}/batches/{batch_id}", headers=headers)
        info.raise_for_status()
        batch = info.json()
        status = batch.get("status")
        print(f"[INFO] batch_id={batch_id} | status={status} | counts={batch.get('request_counts')}")
        out_fid = batch.get("output_file_id")
        if not out_fid:
            print("[WAIT] 任务尚未产出 output_file_id，请稍后再试。")
            return

        print(f"[1/2] Downloading output_file_id={out_fid}...")
        dl = cl.get(f"{BATCH_BASE_URL}/files/{out_fid}/content", headers=headers)
        dl.raise_for_status()
        out_raw_path = Path(args.batch_output)
        out_raw_path.write_bytes(dl.content)
        print(f"      Saved {out_raw_path} ({len(dl.content) / 1e6:.2f} MB)")

    # Merge into bili_spots_cleaned.jsonl with deterministic verification
    cleaned_path = Path(args.cleaned)
    by_id: dict[int, dict] = {}
    if cleaned_path.exists():
        for ln in cleaned_path.open("r", encoding="utf-8"):
            if ln.strip():
                o = json.loads(ln)
                if o.get("cv_id") is not None:
                    by_id[int(o["cv_id"])] = o

    ok_docs = err_docs = l2 = l3 = l4 = 0
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for ln in out_raw_path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        item = json.loads(ln)
        cid_str = str(item.get("custom_id") or "")
        if not cid_str.startswith("cv_"):
            continue
        cv_id = int(cid_str[3:])
        art = raw_articles.get(cv_id)
        if not art:
            continue
        resp = item.get("response") or {}
        if resp.get("status_code") != 200:
            err_docs += 1
            continue
        try:
            content = resp["body"]["choices"][0]["message"]["content"]
            parsed = cleaner._extract_json_obj(content)
            raw_spots = parsed.get("spots") if isinstance(parsed.get("spots"), list) else []
            verified = [
                cleaner.verify_spot(sp, f"{art['title']}\n{art['text']}", known_stations, known_lines)
                for sp in raw_spots
                if isinstance(sp, dict)
            ]
            for sp in verified:
                c = sp["confidence"]
                if c == "L2_verified":
                    l2 += 1
                elif c == "L3_needs_review":
                    l3 += 1
                else:
                    l4 += 1
            by_id[cv_id] = {
                "cv_id": cv_id,
                "url": art.get("url"),
                "title": art.get("title"),
                "scope": art.get("scope"),
                "pub_time": art.get("pub_time"),
                "is_spot_article": bool(parsed.get("is_spot_article")) and len(verified) > 0,
                "reject_reason": str(parsed.get("reject_reason") or ""),
                "spots": verified,
                "model": DEFAULT_MODEL,
                "cleaned_at": now_iso,
            }
            ok_docs += 1
        except Exception:
            err_docs += 1

    with cleaned_path.open("w", encoding="utf-8") as f:
        for cid in sorted(by_id):
            f.write(json.dumps(by_id[cid], ensure_ascii=False) + "\n")

    print(
        f"[2/2] Merged into {cleaned_path} (total={len(by_id):,}) | "
        f"new_ok={ok_docs:,}, new_err={err_docs} | new spots: L2={l2:,}, L3={l3:,}, L4={l4}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--api-key", default="", help="MiMo API key (or env MIMO_API_KEY)")
        p.add_argument("--raw", default="backend/data/bili_articles.jsonl")
        p.add_argument("--cleaned", default="backend/data/bili_spots_cleaned.jsonl")
        p.add_argument("--dict-db", default="backend/data/dict.db")
        p.add_argument("--batch-input", default="backend/data/mimo_batch_input.jsonl")
        p.add_argument("--batch-output", default="backend/data/mimo_batch_output.jsonl")
        p.add_argument("--job-meta", default="backend/data/mimo_batch_job.json")
        p.add_argument("--min-chars", type=int, default=80)

    p_sub = sub.add_parser("submit", help="Build JSONL, upload, and create MiMo cloud batch job")
    add_common(p_sub)
    p_sub.add_argument("--model", default=DEFAULT_MODEL)
    p_sub.add_argument("--name", default="", help="Batch job name (required by MiMo API)")
    p_sub.add_argument("--input-file-id", default="", help="Reuse an already uploaded file_id")
    p_sub.add_argument("--window", default="24h")
    p_sub.add_argument("--thinking", choices=("enabled", "disabled"), default="enabled")
    p_sub.add_argument("--max-tokens", type=int, default=4096)
    p_sub.add_argument("--max-chars", type=int, default=5000)
    p_sub.add_argument("--limit", type=int, default=0)

    p_st = sub.add_parser("status", help="Check MiMo cloud batch job status")
    add_common(p_st)
    p_st.add_argument("--batch-id", default="")

    p_col = sub.add_parser("collect", help="Download batch output, verify evidence, and merge")
    add_common(p_col)
    p_col.add_argument("--batch-id", default="")

    args = parser.parse_args()
    if args.cmd == "submit":
        cmd_submit(args)
    elif args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "collect":
        cmd_collect(args)


if __name__ == "__main__":
    main()
