#!/usr/bin/env python3
"""Resumable Bilibili railfan photo-spot ARTICLE (专栏) text-only crawler.

Strategy:
  - Search Bilibili ARTICLE (专栏) only (highest signal-to-noise ratio).
  - Keep plain text only (strip all image links/markdown images) to minimize
    storage and downstream LLM cleaning token cost.
  - Resumable via JSONL output (already-fetched `cv_id`s are automatically skipped).
  - Uses `bilibili-api-python` / `ykgong/ag-bilibili-api` (`httpx` client).

Auth (required by Bilibili for full article body):
  Export from your own browser cookies (never commit to git):
      export BILI_SESSDATA="..."
      export BILI_BILI_JCT="..."
      export BILI_BUVID3="..."

Usage:
    python3 scripts/crawl_bilibili_articles.py \\
        --output data/bili_articles.jsonl \\
        --cities 北京,上海,广州,深圳,杭州,南京,成都,武汉 \\
        --pages 2 --delay 1.5
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import re
import sys
import time

from bilibili_api import Credential, article, search, select_client

select_client("httpx")

DEFAULT_CITIES = [
    "北京", "上海", "广州", "深圳", "杭州", "南京", "成都", "重庆",
    "武汉", "西安", "郑州", "天津", "沈阳", "哈尔滨", "长春", "大连",
    "济南", "青岛", "苏州", "无锡", "宁波", "温州", "合肥", "福州",
    "厦门", "长沙", "南昌", "南宁", "昆明", "贵阳", "兰州", "太原",
    "石家庄", "呼和浩特", "乌鲁木齐", "西宁", "银川", "拉萨", "徐州", "株洲",
]

DEFAULT_QUERY_TEMPLATES = [
    "{city} 拍火车 机位",
    "{city} 拍车 机位",
    "{city} 铁路 机位",
]

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")


def strip_to_plain_text(raw: str) -> str:
    """Strip markdown images, HTML tags, raw image URLs, and collapse blank lines."""
    s = raw or ""
    s = _MD_IMG_RE.sub("", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _HTML_TAG_RE.sub("", s)
    s = _URL_RE.sub("", s)
    lines = [_MULTI_SPACE_RE.sub(" ", ln).strip() for ln in s.splitlines()]
    s = "\n".join(ln for ln in lines if ln)
    return _MULTI_NL_RE.sub("\n\n", s).strip()


def extract_opus_text(opus_info: dict) -> str:
    """Extract plain text from Bilibili's newer `opus` article payload."""
    parts: list[str] = []
    item = opus_info.get("item") if isinstance(opus_info, dict) else None
    if not isinstance(item, dict):
        item = opus_info if isinstance(opus_info, dict) else {}
    modules = item.get("modules") or []
    for mod in modules:
        if not isinstance(mod, dict):
            continue
        mod_title = mod.get("module_title")
        if isinstance(mod_title, dict) and mod_title.get("text"):
            parts.append(str(mod_title["text"]).strip())
        mod_content = mod.get("module_content")
        if not isinstance(mod_content, dict):
            continue
        for para in mod_content.get("paragraphs") or []:
            if not isinstance(para, dict):
                continue
            text_obj = para.get("text")
            if not isinstance(text_obj, dict):
                continue
            buf: list[str] = []
            for node in text_obj.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                word = node.get("word")
                if isinstance(word, dict) and word.get("words"):
                    buf.append(str(word["words"]))
                elif node.get("orig_text"):
                    buf.append(str(node["orig_text"]))
            line = "".join(buf).strip()
            if line:
                parts.append(line)
    return strip_to_plain_text("\n".join(parts))


def load_credential(cookie_file: Path | None) -> Credential | None:
    sessdata = os.environ.get("BILI_SESSDATA", "").strip()
    bili_jct = os.environ.get("BILI_BILI_JCT", "").strip()
    buvid3 = os.environ.get("BILI_BUVID3", "").strip()
    if cookie_file and cookie_file.exists():
        raw = cookie_file.read_text(encoding="utf-8").strip()
        if raw.startswith("{"):
            data = json.loads(raw)
            sessdata = sessdata or str(data.get("SESSDATA") or data.get("sessdata") or "").strip()
            bili_jct = bili_jct or str(data.get("bili_jct") or "").strip()
            buvid3 = buvid3 or str(data.get("buvid3") or "").strip()
        else:
            for part in raw.split(";"):
                if "=" not in part:
                    continue
                k, v = part.split("=", 1)
                k, v = k.strip(), v.strip()
                if k == "SESSDATA" and not sessdata:
                    sessdata = v
                elif k == "bili_jct" and not bili_jct:
                    bili_jct = v
                elif k == "buvid3" and not buvid3:
                    buvid3 = v
    if not any((sessdata, bili_jct, buvid3)):
        return None
    return Credential(sessdata=sessdata or None, bili_jct=bili_jct or None, buvid3=buvid3 or None)


def load_existing_cv_ids(output_path: Path) -> set[int]:
    done: set[int] = set()
    if not output_path.exists():
        return done
    with output_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if "cv_id" in obj:
                    done.add(int(obj["cv_id"]))
            except Exception:
                continue
    return done


async def fetch_article_text(cv_id: int, cred: Credential | None) -> tuple[str, dict]:
    """Fetch plain text + metadata for a single Bilibili article (`cv_id`)."""
    art = article.Article(cv_id, credential=cred)
    info = {}
    try:
        info = await art.get_info()
    except Exception:
        info = {}

    text = ""
    # Strategy 1: classic article markdown -> plain text
    try:
        await art.fetch_content()
        md = art.markdown()
        text = strip_to_plain_text(md)
    except Exception:
        text = ""

    # Strategy 2: newer opus图文 fallback
    if len(text) < 40:
        try:
            op = await art.turn_to_opus()
            oinfo = await op.get_info()
            opus_txt = extract_opus_text(oinfo)
            if len(opus_txt) > len(text):
                text = opus_txt
        except Exception:
            pass

    return text, info


async def crawl(args: argparse.Namespace) -> None:
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    cred = load_credential(Path(args.cookie_file) if args.cookie_file else None)
    if cred is None and not args.search_only:
        print(
            "[WARN] 未检测到 BILI_SESSDATA/BILI_BUVID3，搜索可正常运行，但拉取专栏正文可能被 B站风控拦截。\n"
            "       建议配置环境变量 BILI_SESSDATA / BILI_BUVID3 或 --cookie-file。",
            file=sys.stderr,
        )

    cities = [c.strip() for c in args.cities.split(",") if c.strip()] if args.cities else DEFAULT_CITIES
    templates = (
        [t.strip() for t in args.templates.split(",") if t.strip()]
        if args.templates
        else DEFAULT_QUERY_TEMPLATES
    )

    done_ids = load_existing_cv_ids(output_path)
    print(f"[INFO] Output: {output_path} | Already crawled: {len(done_ids)} articles | Cities: {len(cities)}")

    # Phase 1: Discover candidate articles across cities
    candidates: dict[int, dict] = {}
    for city in cities:
        for tmpl in templates:
            query = tmpl.format(city=city)
            for page in range(1, args.pages + 1):
                try:
                    res = await search.search_by_type(
                        query,
                        search_type=search.SearchObjectType.ARTICLE,
                        page=page,
                    )
                    rows = res.get("result") or []
                except Exception as exc:
                    print(f"[WARN] Search failed ({query} p{page}): {exc}", file=sys.stderr)
                    await asyncio.sleep(args.delay * 2)
                    break

                if not rows:
                    break

                new_in_page = 0
                for r in rows:
                    try:
                        cv_id = int(r["id"])
                    except Exception:
                        continue
                    if cv_id in done_ids or cv_id in candidates:
                        continue
                    title = strip_to_plain_text(str(r.get("title") or ""))
                    pub_ts = r.get("pub_time") or 0
                    pub_year = datetime.fromtimestamp(pub_ts, tz=timezone.utc).year if pub_ts else 0
                    if args.min_year and pub_year and pub_year < args.min_year:
                        continue
                    candidates[cv_id] = {
                        "cv_id": cv_id,
                        "url": f"https://www.bilibili.com/read/cv{cv_id}",
                        "title": title,
                        "desc": strip_to_plain_text(str(r.get("desc") or "")),
                        "author": str(r.get("author") or ""),
                        "pub_time": (
                            datetime.fromtimestamp(pub_ts, tz=timezone.utc).strftime("%Y-%m-%d")
                            if pub_ts
                            else ""
                        ),
                        "views": int(r.get("view") or 0),
                        "likes": int(r.get("like") or 0),
                        "scope": city,
                        "query": query,
                    }
                    new_in_page += 1
                print(f"  [SEARCH] {query} p{page}: {len(rows)} hits, +{new_in_page} new (queue={len(candidates)})")
                await asyncio.sleep(args.delay + random.uniform(0.1, 0.5))

    print(f"[INFO] Discovery complete: {len(candidates)} new candidate articles to fetch.")
    if args.search_only:
        with output_path.open("a", encoding="utf-8") as f:
            for item in candidates.values():
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        print(f"[DONE] --search-only wrote {len(candidates)} candidate metadata rows.")
        return

    # Phase 2: Fetch plain text per article (resumable append)
    ok_count = 0
    empty_count = 0
    items = list(candidates.values())
    if args.max_articles > 0:
        items = items[: args.max_articles]

    with output_path.open("a", encoding="utf-8") as out_f:
        for idx, item in enumerate(items, start=1):
            cv_id = item["cv_id"]
            text, info = await fetch_article_text(cv_id, cred)
            if info:
                item["title"] = strip_to_plain_text(str(info.get("title") or item["title"]))
                if not item["author"] and info.get("author_name"):
                    item["author"] = str(info["author_name"])
            if not text and item.get("desc"):
                text = item["desc"]

            item["text"] = text
            item["char_count"] = len(text)
            item["fetch_ok"] = len(text) >= args.min_chars
            item["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

            if item["fetch_ok"]:
                ok_count += 1
            else:
                empty_count += 1

            out_f.write(json.dumps(item, ensure_ascii=False) + "\n")
            out_f.flush()

            if idx % 10 == 0 or idx == len(items):
                print(
                    f"  [FETCH] {idx}/{len(items)} | ok={ok_count}, short/blocked={empty_count} | last=cv{cv_id} ({len(text)} chars)"
                )
            await asyncio.sleep(args.delay + random.uniform(0.2, 0.7))

    print(f"[DONE] Fetched {len(items)} articles -> {output_path} (ok={ok_count}, short/blocked={empty_count})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="data/bili_articles.jsonl", help="Output JSONL path (resumable)")
    parser.add_argument("--cities", default="", help="Comma-separated cities (default: 40 major hubs)")
    parser.add_argument("--templates", default="", help="Comma-separated query templates with {city}")
    parser.add_argument("--pages", type=int, default=2, help="Search pages per query (default: 2)")
    parser.add_argument("--min-year", type=int, default=2021, help="Skip articles older than year (default: 2021)")
    parser.add_argument("--min-chars", type=int, default=80, help="Min plain-text chars to mark fetch_ok=true")
    parser.add_argument("--max-articles", type=int, default=0, help="Limit fetched articles (0 = unlimited)")
    parser.add_argument("--delay", type=float, default=1.5, help="Base delay seconds between requests")
    parser.add_argument("--cookie-file", default="", help="Optional cookie file (JSON or raw Cookie header string)")
    parser.add_argument("--search-only", action="store_true", help="Only run search discovery, skip body fetch")
    args = parser.parse_args()
    asyncio.run(crawl(args))


if __name__ == "__main__":
    main()
