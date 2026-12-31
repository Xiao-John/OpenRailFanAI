#!/usr/bin/env python3
"""Resumable Chinese Wikipedia railway knowledge corpus crawler (MediaWiki API + cross-source dedup).

Strategy:
  - Recursive BFS over curated Chinese railway root categories (EMU, locomotives, lines, stations,
    timetables/services, bureaus, signaling, railfan culture, rail history, high-speed rail).
  - Batch fetches full wikitext via `prop=revisions&rvslots=main` (50 pages per HTTP request — fast & polite).
  - Cleans wikitext into readable Simplified Chinese plain text (uses `opencc` if installed).
  - Strict relevance guard (drops stray non-rail noise, disambiguation pages, stubs, templates).
  - Multi-layer dedup via `corpus_dedup.DedupIndex` (doc_id + exact raw/norm SHA-256 + title + 64-bit SimHash).
  - Periodically syncs gzipped JSONL & manifest to Aliyun OSS (`oss://.../mass/wiki_rail_v1/`).
"""
from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime, timezone
import gzip
import hashlib
import html as html_lib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from corpus_dedup import DedupIndex  # noqa: E402

WIKI_API = "https://zh.wikipedia.org/w/api.php"
USER_AGENT = "RailFanLM-CorpusBot/1.0 (https://railfanai.pages.dev; open railway research)"

# (category_title, max_depth)
ROOT_CATEGORIES: list[tuple[str, int]] = [
    ("Category:中国铁路", 3),
    ("Category:中国高速铁路", 3),
    ("Category:中国铁路动车组", 3),
    ("Category:中国铁路机车", 3),
    ("Category:中国铁路客车", 3),
    ("Category:中国铁路车站", 2),
    ("Category:中国铁路线路", 3),
    ("Category:中国铁路车次", 2),
    ("Category:中国铁路局集团公司", 2),
    ("Category:中国铁路历史", 2),
    ("Category:铁路术语", 2),
    ("Category:铁路信号", 2),
    ("Category:铁路技术", 2),
    ("Category:铁路车辆", 2),
    ("Category:铁道迷", 2),
    ("Category:高速铁路", 2),
    ("Category:电气化铁路", 2),
    ("Category:铁路运输", 2),
]

_SKIP_CAT_SUBSTRINGS = (
    "模板", "导航", "人物", "官员", "事故", "灾难", "事件", "影视", "歌曲", "游戏",
    "动漫", "小说", "漫画", "邮票", "徽章", "图片", "维基", "小作品", "重定向",
    "消歧义", "争议", "犯罪", "企业家", "运动员", "演员", "铁路公司列表", "博物馆",
    "餐厅", "酒店", "旅游景点", "地铁", "轻轨", "有轨电车", "单轨", "缆车", "公交",
)

_RAIL_KEYWORDS = (
    "铁路", "高铁", "高速铁路", "动车", "列车", "机车", "客车", "货车", "车站", "站场",
    "车次", "复兴号", "和谐号", "CRH", "CR400", "CR300", "CR200", "CR450", "HXD", "DF",
    "SS", "道岔", "信号", "闭塞", "接触网", "牵引", "转向架", "编组", "轨距", "铁道",
    "国铁", "铁路局", "动车所", "机务段", "车辆段", "车务段", "普速", "卧铺", "硬座",
    "二等座", "一等座", "商务座", "正线", "复线", "电气化", "枢纽", "干线", "支线",
    "隧道", "桥梁", "展线", "提速", "调图", "12306", "Rail", "Train", "Locomotive",
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_REF_TAG_RE = re.compile(r"<ref[^>]*>.*?</ref>|<ref[^/>]*/>", re.S | re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_FILE_LINK_RE = re.compile(r"\[\[(?:File|Image|档案|文件|图像|Category|分类|分類|Portal|Template):[^\]]+\]\]", re.I)
_EXT_LINK_RE = re.compile(r"\[https?://\S+\s+([^\]]+)\]")
_RAW_URL_RE = re.compile(r"https?://\S+")
_PIPE_LINK_RE = re.compile(r"\[\[[^|\]]+\|([^\]]+)\]\]")
_PLAIN_LINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
_HEADING_RE = re.compile(r"^(=+)\s*(.*?)\s*\1\s*$", re.M)
_TABLE_RE = re.compile(r"\{\|.*?\|\}", re.S)
_MULTI_NL_RE = re.compile(r"\n{3,}")
_MULTI_SP_RE = re.compile(r"[ \t]{2,}")

# Trailing low-value sections to drop
_TAIL_SECTIONS = ("参见", "参看", "外部链接", "外部連結", "参考文献", "參考文獻", "注释", "註釋", "脚注", "腳註", "延伸阅读", "延伸閱讀", "参考资料", "參考資料")


def strip_nested_templates(wikitext: str) -> str:
    """Remove MediaWiki `{{ ... }}` templates cleanly while keeping simple text fallback where safe."""
    out: list[str] = []
    depth = 0
    i = 0
    n = len(wikitext)
    while i < n:
        if i + 1 < n and wikitext[i] == "{" and wikitext[i + 1] == "{":
            depth += 1
            i += 2
            continue
        if i + 1 < n and wikitext[i] == "}" and wikitext[i + 1] == "}":
            if depth > 0:
                depth -= 1
            i += 2
            continue
        if depth == 0:
            out.append(wikitext[i])
        i += 1
    return "".join(out)


def clean_wikitext(raw: str) -> str:
    if not raw:
        return ""
    s = raw
    if re.match(r"^\s*#(?:REDIRECT|重定向)", s, re.I):
        return ""
    s = _COMMENT_RE.sub("", s)
    s = _REF_TAG_RE.sub("", s)
    s = _TABLE_RE.sub("\n", s)
    s = _FILE_LINK_RE.sub("", s)
    s = strip_nested_templates(s)
    s = _EXT_LINK_RE.sub(r"\1", s)
    s = _RAW_URL_RE.sub("", s)
    s = _PIPE_LINK_RE.sub(r"\1", s)
    s = _PLAIN_LINK_RE.sub(r"\1", s)
    s = _HTML_TAG_RE.sub("", s)
    s = html_lib.unescape(s)
    s = s.replace("'''", "").replace("''", "")

    kept_lines: list[str] = []
    for raw_ln in s.splitlines():
        ln = raw_ln.strip()
        if not ln:
            kept_lines.append("")
            continue
        hm = _HEADING_RE.match(ln)
        if hm:
            htitle = hm.group(2).strip()
            if htitle in _TAIL_SECTIONS:
                break
            kept_lines.append(f"\n{htitle}")
            continue
        if ln.startswith(("|", "!", "{|", "|}", "__")):
            continue
        ln = re.sub(r"^[*#;:]+\s*", "- ", ln)
        ln = _MULTI_SP_RE.sub(" ", ln).strip()
        if ln and ln != "-":
            kept_lines.append(ln)

    text = "\n".join(kept_lines)
    text = _MULTI_NL_RE.sub("\n\n", text).strip()
    return text


def is_rail_relevant(title: str, text: str) -> bool:
    if any(bad in title for bad in ("消歧义", "模板:", "Portal:", "Wikipedia:")):
        return False
    combined_head = title + " " + text[:1500]
    if any(k in title for k in _RAIL_KEYWORDS):
        return True
    hits = sum(1 for k in _RAIL_KEYWORDS if k in combined_head)
    return hits >= 2


def estimate_tokens(text: str) -> int:
    cjk = len(_CJK_RE.findall(text))
    other = max(0, len(text) - cjk)
    return max(1, int(cjk * 0.65 + other * 0.28))


def make_doc_id(page_id: int) -> str:
    return hashlib.sha256(f"zhwiki:{page_id}".encode("utf-8")).hexdigest()[:24]


def build_converter() -> Any:
    try:
        from opencc import OpenCC
        return OpenCC("t2s")
    except Exception:
        return None


def sync_to_oss(out_dir: Path, oss_prefix: str, oss_endpoint: str, stats: dict[str, int]) -> None:
    if not oss_prefix:
        return
    jsonl_path = out_dir / "corpus.jsonl"
    if not jsonl_path.exists():
        return
    gz_path = out_dir / "corpus.jsonl.gz"
    manifest_path = out_dir / "manifest.json"

    docs = total_chars = total_tokens = 0
    by_category: dict[str, int] = {}
    with jsonl_path.open("r", encoding="utf-8") as src, gzip.open(gz_path, "wt", encoding="utf-8") as dst:
        for line in src:
            line = line.strip()
            if not line:
                continue
            dst.write(line + "\n")
            try:
                obj = json.loads(line)
                docs += 1
                total_chars += int(obj.get("chars") or 0)
                total_tokens += int(obj.get("tokens") or 0)
                c = str(obj.get("category") or "unknown")
                by_category[c] = by_category.get(c, 0) + 1
            except Exception:
                continue

    manifest = {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "docs": docs,
        "total_chars": total_chars,
        "est_tokens": total_tokens,
        "source": "zhwiki",
        "by_category": by_category,
        "dedup_stats": stats,
        "oss_prefix": oss_prefix,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    prefix = oss_prefix.rstrip("/")
    for local_file, remote_name in [(gz_path, "corpus.jsonl.gz"), (manifest_path, "manifest.json")]:
        cmd = [
            "aliyun", "oss", "cp", str(local_file), f"{prefix}/{remote_name}",
            "--endpoint", oss_endpoint, "-f",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            print(f"[WARN] OSS upload failed for {remote_name}: {res.stderr.strip()}", file=sys.stderr, flush=True)
        else:
            print(
                f"[OSS] Synced {remote_name} -> {prefix}/{remote_name} "
                f"(docs={docs:,}, chars={total_chars:,}, est_tokens={total_tokens:,}, dups={stats.get('dup_total', 0)})",
                flush=True,
            )


def crawl(args: argparse.Namespace) -> None:
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "corpus.jsonl"

    converter = build_converter()
    print(f"[INFO] OpenCC t2s enabled: {converter is not None}", flush=True)

    dedup = DedupIndex(max_hamming=args.max_hamming, dedup_titles=True)
    for seed_raw in args.seed_files:
        sp = Path(seed_raw)
        if sp.exists():
            n = dedup.seed_file(sp)
            print(f"[DEDUP] Seeded {n:,} docs from {sp}", flush=True)
    if jsonl_path.exists():
        n = dedup.seed_file(jsonl_path)
        print(f"[DEDUP] Resumed {n:,} existing docs from {jsonl_path}", flush=True)

    client = httpx.Client(
        headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"},
        timeout=25.0,
        follow_redirects=True,
    )

    def api_get(params: dict[str, Any]) -> dict[str, Any]:
        params = {**params, "format": "json"}
        for attempt in range(4):
            try:
                r = client.get(WIKI_API, params=params)
                if r.status_code in (429, 503):
                    wait = 5 * (attempt + 1)
                    time.sleep(wait)
                    continue
                if r.status_code != 200:
                    time.sleep(2 * (attempt + 1))
                    continue
                return r.json() or {}
            except Exception:
                time.sleep(2 * (attempt + 1))
        return {}

    # Phase 1: BFS category traversal
    visited_cats: set[str] = set()
    page_id_to_cat: dict[int, str] = {}
    queue: deque[tuple[str, int, str]] = deque()
    for root_cat, max_d in ROOT_CATEGORIES:
        queue.append((root_cat, 0, root_cat.replace("Category:", "")))
        visited_cats.add(root_cat)

    print(f"[INFO] Phase 1: BFS over {len(ROOT_CATEGORIES)} root categories (max_cats={args.max_cats}, max_pages={args.max_pages})", flush=True)
    while queue and len(visited_cats) <= args.max_cats and len(page_id_to_cat) < args.max_pages:
        cat_title, depth, root_label = queue.popleft()
        cmcontinue: str | None = None
        while True:
            params: dict[str, Any] = {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": cat_title,
                "cmlimit": "500",
                "cmtype": "page|subcat",
            }
            if cmcontinue:
                params["cmcontinue"] = cmcontinue
            data = api_get(params)
            members = (data.get("query") or {}).get("categorymembers") or []
            for m in members:
                ns = m.get("ns")
                title = str(m.get("title") or "")
                if ns == 0:
                    pid = int(m["pageid"])
                    if pid not in page_id_to_cat and make_doc_id(pid) not in dedup.doc_ids:
                        page_id_to_cat[pid] = root_label
                elif ns == 14 and depth < args.max_depth:
                    if title in visited_cats:
                        continue
                    if any(bad in title for bad in _SKIP_CAT_SUBSTRINGS):
                        continue
                    visited_cats.add(title)
                    queue.append((title, depth + 1, root_label))
            cmcontinue = (data.get("continue") or {}).get("cmcontinue")
            if not cmcontinue or len(page_id_to_cat) >= args.max_pages:
                break
            time.sleep(0.15)
        if len(visited_cats) % 50 == 0:
            print(f"  [BFS] cats={len(visited_cats)}, queue={len(queue)}, unique_pages={len(page_id_to_cat):,}", flush=True)
        time.sleep(0.12)

    all_pids = list(page_id_to_cat.keys())
    if args.max_pages > 0:
        all_pids = all_pids[: args.max_pages]
    print(f"[INFO] Phase 1 done: {len(visited_cats)} categories scanned -> {len(all_pids):,} unique article pageids.", flush=True)

    # Phase 2: Batch fetch revisions (50 pages per call) -> clean -> dedup -> append
    stats: dict[str, int] = {
        "dup_total": 0,
        "dup_doc_id": 0,
        "dup_exact_raw": 0,
        "dup_exact_norm": 0,
        "dup_exact_title": 0,
        "dup_near_simhash": 0,
        "skipped_short": 0,
        "skipped_irrelevant": 0,
    }
    new_docs = 0
    batch_size = 40

    try:
        with jsonl_path.open("a", encoding="utf-8") as out_f:
            for start in range(0, len(all_pids), batch_size):
                batch = all_pids[start : start + batch_size]
                data = api_get({
                    "action": "query",
                    "pageids": "|".join(str(pid) for pid in batch),
                    "prop": "revisions",
                    "rvprop": "content|timestamp",
                    "rvslots": "main",
                })
                pages = (data.get("query") or {}).get("pages") or {}
                for pid_str, pinfo in pages.items():
                    try:
                        pid = int(pid_str)
                    except Exception:
                        continue
                    if pid <= 0 or "missing" in pinfo:
                        continue
                    title = str(pinfo.get("title") or "").strip()
                    revs = pinfo.get("revisions") or []
                    if not revs:
                        continue
                    raw_wt = str(((revs[0].get("slots") or {}).get("main") or {}).get("*") or "")
                    rev_ts = str(revs[0].get("timestamp") or "")
                    cleaned = clean_wikitext(raw_wt)
                    if converter is not None:
                        title = converter.convert(title)
                        cleaned = converter.convert(cleaned)

                    if len(cleaned) < args.min_chars:
                        stats["skipped_short"] += 1
                        continue
                    if not is_rail_relevant(title, cleaned):
                        stats["skipped_irrelevant"] += 1
                        continue

                    doc_id = make_doc_id(pid)
                    full_text = f"{title}\n\n{cleaned}"
                    reason, fp, rh, nh = dedup.check_and_add(doc_id=doc_id, title=title, text=full_text)
                    if reason is not None:
                        stats["dup_total"] += 1
                        stats[f"dup_{reason}"] = stats.get(f"dup_{reason}", 0) + 1
                        continue

                    cat_label = page_id_to_cat.get(pid, "中国铁路")
                    rec = {
                        "doc_id": doc_id,
                        "raw_id": f"zhwiki:{pid}",
                        "title": title,
                        "source": "zhwiki",
                        "url": f"https://zh.wikipedia.org/?curid={pid}",
                        "group": "encyclopedia",
                        "category": cat_label,
                        "lang": "zh",
                        "chars": len(full_text),
                        "tokens": estimate_tokens(full_text),
                        "text_sha256": rh,
                        "norm_sha256": nh,
                        "simhash64": f"{fp:016x}",
                        "rev_timestamp": rev_ts,
                        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "text": full_text,
                    }
                    out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    new_docs += 1
                    if new_docs % args.sync_every == 0:
                        out_f.flush()
                        sync_to_oss(out_dir, args.oss_prefix, args.oss_endpoint, stats)
                out_f.flush()
                if (start // batch_size + 1) % 10 == 0 or start + batch_size >= len(all_pids):
                    print(
                        f"  [FETCH] {min(start + batch_size, len(all_pids)):,}/{len(all_pids):,} | "
                        f"new={new_docs:,} | dup={stats['dup_total']:,} | irrel={stats['skipped_irrelevant']:,}",
                        flush=True,
                    )
                time.sleep(args.delay)
    finally:
        client.close()

    sync_to_oss(out_dir, args.oss_prefix, args.oss_endpoint, stats)
    print(f"[DONE] Wikipedia crawl finished: +{new_docs:,} new docs | stats={json.dumps(stats)}", flush=True)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output-dir", default="/tmp/railfanlm_wiki")
    p.add_argument("--max-depth", type=int, default=2)
    p.add_argument("--max-cats", type=int, default=900)
    p.add_argument("--max-pages", type=int, default=12000)
    p.add_argument("--min-chars", type=int, default=220)
    p.add_argument("--delay", type=float, default=0.35)
    p.add_argument("--max-hamming", type=int, default=3)
    p.add_argument("--sync-every", type=int, default=400)
    p.add_argument("--seed-files", nargs="*", default=[])
    p.add_argument("--oss-prefix", default="")
    p.add_argument("--oss-endpoint", default="https://oss-cn-hangzhou.aliyuncs.com")
    args = p.parse_args()
    crawl(args)


if __name__ == "__main__":
    main()
