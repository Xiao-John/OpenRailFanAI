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

from bilibili_api import Credential, search, select_client
import httpx

select_client("httpx")

_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_INITIAL_STATE_RE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\});\s*(?:\(function|</script>)", re.S)

DEFAULT_CITIES = [
    # 一线及重点枢纽（29 城）
    "北京", "上海", "广州", "深圳", "杭州", "南京", "成都", "重庆",
    "武汉", "西安", "郑州", "天津", "沈阳", "哈尔滨", "济南", "青岛",
    "苏州", "宁波", "合肥", "福州", "厦门", "长沙", "南昌", "南宁",
    "昆明", "兰州", "太原", "石家庄", "乌鲁木齐",
    # 其余省会及高频车迷拍摄城市（40 城）
    "长春", "大连", "呼和浩特", "银川", "西宁", "拉萨", "贵阳", "海口",
    "无锡", "常州", "扬州", "南通", "徐州", "嘉兴", "绍兴", "金华", "温州",
    "蚌埠", "芜湖", "阜阳", "株洲", "衡阳", "怀化", "洛阳", "商丘",
    "襄阳", "宜昌", "绵阳", "宝鸡", "大同", "包头", "唐山", "秦皇岛",
    "烟台", "潍坊", "齐齐哈尔", "牡丹江", "鹰潭", "九江", "赣州",
    "柳州", "桂林", "泉州", "湛江", "遵义",
]

DEFAULT_LINES = [
    "京沪线", "京广线", "陇海线", "沪昆线", "京哈线", "丰沙线", "京原线",
    "京包线", "成昆线", "宝成线", "兰新线", "青藏线", "焦柳线", "鹰厦线",
    "杭深线", "萧甬线", "宣杭线", "沪宁线", "胶济线", "沈大线", "滨洲线",
    "南昆线", "渝怀线", "贵广线", "合福线",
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


def _extract_nodes_text(text_obj: dict) -> str:
    if not isinstance(text_obj, dict):
        return ""
    buf: list[str] = []
    for node in text_obj.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        word = node.get("word")
        if isinstance(word, dict) and word.get("words"):
            buf.append(str(word["words"]))
        elif node.get("orig_text"):
            buf.append(str(node["orig_text"]))
    return "".join(buf).strip()


def extract_opus_text(opus_info: dict) -> tuple[str, dict]:
    """Extract plain text and author/pub metadata from Bilibili `opus` `detail` payload."""
    parts: list[str] = []
    meta: dict = {}
    item = opus_info.get("item") if isinstance(opus_info, dict) else None
    if not isinstance(item, dict):
        item = opus_info if isinstance(opus_info, dict) else {}
    modules = item.get("modules") or []
    for mod in modules:
        if not isinstance(mod, dict):
            continue
        mod_author = mod.get("module_author")
        if isinstance(mod_author, dict):
            if mod_author.get("name"):
                meta["author"] = str(mod_author["name"])
            if mod_author.get("pub_ts"):
                meta["pub_ts"] = int(mod_author["pub_ts"])
        mod_title = mod.get("module_title")
        if isinstance(mod_title, dict) and mod_title.get("text"):
            parts.append(str(mod_title["text"]).strip())
        mod_content = mod.get("module_content")
        if not isinstance(mod_content, dict):
            continue
        for para in mod_content.get("paragraphs") or []:
            if not isinstance(para, dict):
                continue
            for key in ("text", "heading", "blockquote"):
                if isinstance(para.get(key), dict):
                    ln = _extract_nodes_text(para[key])
                    if ln:
                        parts.append(ln)
            lst = para.get("list")
            if isinstance(lst, dict):
                for li in lst.get("items") or []:
                    if isinstance(li, dict):
                        ln = _extract_nodes_text(li)
                        if ln:
                            parts.append(f"- {ln}")
    return strip_to_plain_text("\n".join(parts)), meta


def load_credentials(cookie_file: Path | None) -> list[Credential]:
    """Load one or more Bilibili credentials from BILI_SESSDATA_LIST / BILI_SESSDATA / cookie_file."""
    creds: list[Credential] = []
    seen: set[str] = set()

    def _add(sd: str, jct: str = "", b3: str = "") -> None:
        sd = sd.strip()
        if not sd or sd in seen:
            return
        seen.add(sd)
        creds.append(Credential(sessdata=sd, bili_jct=jct.strip() or None, buvid3=b3.strip() or None))

    raw_list = os.environ.get("BILI_SESSDATA_LIST", "").strip()
    if raw_list:
        for item in re.split(r"[\n,;]+", raw_list):
            _add(item)

    single = os.environ.get("BILI_SESSDATA", "").strip()
    if single:
        _add(single, os.environ.get("BILI_BILI_JCT", ""), os.environ.get("BILI_BUVID3", ""))

    if cookie_file and cookie_file.exists():
        raw = cookie_file.read_text(encoding="utf-8").strip()
        if raw.startswith("["):
            for entry in json.loads(raw):
                if isinstance(entry, str):
                    _add(entry)
                elif isinstance(entry, dict):
                    _add(str(entry.get("SESSDATA") or entry.get("sessdata") or ""),
                         str(entry.get("bili_jct") or ""), str(entry.get("buvid3") or ""))
        elif raw.startswith("{"):
            data = json.loads(raw)
            _add(str(data.get("SESSDATA") or data.get("sessdata") or ""),
                 str(data.get("bili_jct") or ""), str(data.get("buvid3") or ""))
        else:
            for line in raw.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "SESSDATA=" in line:
                    sd = jct = b3 = ""
                    for part in line.split(";"):
                        if "=" not in part:
                            continue
                        k, v = (x.strip() for x in part.split("=", 1))
                        if k == "SESSDATA":
                            sd = v
                        elif k == "bili_jct":
                            jct = v
                        elif k == "buvid3":
                            b3 = v
                    _add(sd, jct, b3)
                else:
                    _add(line)

    return creds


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


async def fetch_article_text(
    cv_id: int,
    http_client: httpx.AsyncClient,
) -> tuple[str, dict]:
    """Fetch full plain text + metadata for a Bilibili article via `/read/cv{id}/` -> `/opus/...`."""
    url = f"https://www.bilibili.com/read/cv{cv_id}/"
    for attempt in range(3):
        try:
            resp = await http_client.get(url, timeout=20.0)
            if resp.status_code in (412, 429):
                await asyncio.sleep(5 * (attempt + 1))
                continue
            if resp.status_code != 200:
                return "", {}
            html = resp.text
            m = _INITIAL_STATE_RE.search(html)
            if m:
                state = json.loads(m.group(1))
                if isinstance(state.get("detail"), dict):
                    txt, meta = extract_opus_text(state["detail"])
                    if txt:
                        return txt, meta
                read_info = state.get("readInfo")
                if isinstance(read_info, dict) and read_info.get("content"):
                    txt = strip_to_plain_text(str(read_info["content"]))
                    meta = {
                        "title": str(read_info.get("title") or ""),
                        "author": str((read_info.get("author") or {}).get("name") or ""),
                    }
                    return txt, meta
            return "", {}
        except Exception:
            await asyncio.sleep(2 * (attempt + 1))
    return "", {}


async def crawl(args: argparse.Namespace) -> None:
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    creds = load_credentials(Path(args.cookie_file) if args.cookie_file else None)
    if not creds and not args.search_only:
        print(
            "[WARN] 未检测到 BILI_SESSDATA/BILI_SESSDATA_LIST，搜索可正常运行，但拉取专栏正文可能被 B站风控拦截。\n"
            "       建议配置环境变量 BILI_SESSDATA / BILI_SESSDATA_LIST 或 --cookie-file。",
            file=sys.stderr,
        )

    cities = [c.strip() for c in args.cities.split(",") if c.strip()] if args.cities else list(DEFAULT_CITIES)
    if args.include_lines:
        cities.extend(DEFAULT_LINES)
    templates = (
        [t.strip() for t in args.templates.split(",") if t.strip()]
        if args.templates
        else DEFAULT_QUERY_TEMPLATES
    )

    done_ids = load_existing_cv_ids(output_path)
    print(
        f"[INFO] Output: {output_path} | Already crawled: {len(done_ids)} articles | "
        f"Scopes: {len(cities)} | Cookie pool: {len(creds)} account(s)"
    )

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
    consecutive_empty = 0
    items = list(candidates.values())
    if args.max_articles > 0:
        items = items[: args.max_articles]

    headers = {
        "User-Agent": _BROWSER_UA,
        "Referer": "https://www.bilibili.com/",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }

    # Build one independent AsyncClient + unique buvid3 per credential for round-robin rotation
    pool_creds = creds if creds else [None]
    clients: list[httpx.AsyncClient] = []
    try:
        for c in pool_creds:
            cl = httpx.AsyncClient(follow_redirects=True, headers=headers)
            ck: dict[str, str] = {}
            if c is not None:
                if c.sessdata:
                    ck["SESSDATA"] = c.sessdata
                if c.bili_jct:
                    ck["bili_jct"] = c.bili_jct
                if c.buvid3:
                    ck["buvid3"] = c.buvid3
            if "buvid3" not in ck:
                try:
                    spi = await cl.get("https://api.bilibili.com/x/frontend/finger/spi", timeout=10.0)
                    b3 = (spi.json().get("data") or {}).get("b_3")
                    if b3:
                        ck["buvid3"] = b3
                except Exception:
                    pass
            cl.cookies.update(ck)
            clients.append(cl)

        with output_path.open("a", encoding="utf-8") as out_f:
            for idx, item in enumerate(items, start=1):
                cv_id = item["cv_id"]
                http_client = clients[(idx - 1) % len(clients)]
                text, info = await fetch_article_text(cv_id, http_client)
                if info:
                    if info.get("title"):
                        item["title"] = strip_to_plain_text(str(info["title"]))
                    if not item["author"] and info.get("author"):
                        item["author"] = str(info["author"])
                    if not item["pub_time"] and info.get("pub_ts"):
                        item["pub_time"] = datetime.fromtimestamp(
                            int(info["pub_ts"]), tz=timezone.utc
                        ).strftime("%Y-%m-%d")
                if not text:
                    consecutive_empty += 1
                    empty_count += 1
                    if consecutive_empty >= args.max_consecutive_errors:
                        print(
                            f"[STOP] 连续 {consecutive_empty} 篇未取到正文（疑似触发 B站限速），安全中止以便稍后断点续传。",
                            file=sys.stderr,
                            flush=True,
                        )
                        break
                    await asyncio.sleep(args.delay * 3)
                    continue

                consecutive_empty = 0
                item["text"] = text
                item["char_count"] = len(text)
                item["body_fetched"] = True
                item["fetch_ok"] = len(text) >= args.min_chars
                item["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

                if item["fetch_ok"]:
                    ok_count += 1
                else:
                    empty_count += 1

                out_f.write(json.dumps(item, ensure_ascii=False) + "\n")
                out_f.flush()

                if idx % 20 == 0 or idx == len(items):
                    print(
                        f"  [FETCH] {idx}/{len(items)} | ok={ok_count}, short/skipped={empty_count} | last=cv{cv_id} ({len(text)} chars)",
                        flush=True,
                    )
                await asyncio.sleep(args.delay + random.uniform(0.2, 0.5))
    finally:
        for cl in clients:
            await cl.aclose()

    print(f"[DONE] Fetched {len(items)} articles -> {output_path} (ok={ok_count}, short/blocked={empty_count})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="data/bili_articles.jsonl", help="Output JSONL path (resumable)")
    parser.add_argument("--cities", default="", help="Comma-separated cities (default: 69 nationwide hubs)")
    parser.add_argument("--include-lines", action="store_true", help="Also search 25 major railway trunk lines")
    parser.add_argument("--templates", default="", help="Comma-separated query templates with {city}")
    parser.add_argument("--pages", type=int, default=2, help="Search pages per query (default: 2)")
    parser.add_argument("--min-year", type=int, default=2021, help="Skip articles older than year (default: 2021)")
    parser.add_argument("--min-chars", type=int, default=80, help="Min plain-text chars to mark fetch_ok=true")
    parser.add_argument("--max-articles", type=int, default=0, help="Limit fetched articles (0 = unlimited)")
    parser.add_argument("--delay", type=float, default=2.5, help="Base delay seconds between requests (default: 2.5)")
    parser.add_argument("--max-consecutive-errors", type=int, default=5, help="Abort safely after N consecutive empty bodies")
    parser.add_argument("--cookie-file", default="", help="Optional cookie file (JSON or raw Cookie header string)")
    parser.add_argument("--search-only", action="store_true", help="Only run search discovery, skip body fetch")
    args = parser.parse_args()
    asyncio.run(crawl(args))


if __name__ == "__main__":
    main()
