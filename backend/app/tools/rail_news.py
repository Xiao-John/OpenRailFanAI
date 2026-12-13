"""Read recent headlines from two fixed, public railway indexes on demand."""
from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from itertools import groupby, zip_longest
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock
from urllib.parse import urljoin, urlsplit

import httpx

from app.dates import railway_today
from app.query_cache import QueryCache
from app.tools._http import get_text_ex
from app.tools.base import Tool, ToolResult


@dataclass(frozen=True)
class Feed:
    name: str
    index: str
    article_path: re.Pattern


FEEDS = {
    "report": Feed("人民铁道网", "https://www.peoplerail.com/rail/list-2764-1.html",
                   re.compile(r"/rail/show-(\d+)-\d+-\d+\.html")),
    "notice": Feed("铁路12306", "https://www.12306.cn/mormhweb/zxdt/index_zxdt.html",
                   re.compile(r"/mormhweb/zxdt(?:_news)?/\d{6}/t\d{8}_\d+\.html")),
}
_TOPICS = {"2926": "综合", "2928": "安全", "2930": "运输", "2932": "科技",
           "2934": "建设", "2936": "国际", "2938": "经营", "2950": "党建"}
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# The channel index includes the date in a commented paragraph on some pages.
_COMMENT_DATE = re.compile(r"""<p\s+class=["']rq fr["']\s*>\s*(\d{4}-\d{2}-\d{2})\s*</p>""", re.I)
_WINDOW_DAYS = 30
_TTL = 15 * 60
_STALE_TTL = 24 * 3600
_FETCH_TIMEOUT = 10
_FLIGHTS = QueryCache("rail_news", capacity=len(FEEDS))
_LOCK = Lock()


@dataclass(frozen=True)
class Snapshot:
    headlines: tuple[dict, ...]
    sampled: float
    stale: bool = False

    @property
    def fetched_at(self) -> str:
        return datetime.fromtimestamp(self.sampled, timezone.utc).isoformat(timespec="seconds")

    def valid(self, ttl: int) -> bool:
        return 0 <= _now() - self.sampled < ttl


# Only provider indexes are shared. Neither search terms nor account details are cached.
_LAST_GOOD: dict[str, tuple[Path | None, Snapshot]] = {}


def _now() -> float:
    return datetime.now(timezone.utc).timestamp()


def _cache_path() -> Path | None:
    from app.data_sync.service import configured_paths
    try:
        target, state = configured_paths()
        return state if target.resolve() != state.resolve() else None
    except (OSError, RuntimeError, ValueError):
        return None


def _headline(channel: str, title: str, day: str, url: str) -> dict | None:
    if not all(isinstance(s, str) for s in (title, day, url)):
        return None
    title = " ".join(title.split())
    if not 2 <= len(title) <= 240 or not _DATE.fullmatch(day) or len(url) > 256:
        return None
    feed = FEEDS[channel]
    try:
        date.fromisoformat(day)
        link = urlsplit(url)
    except ValueError:
        return None
    match = feed.article_path.fullmatch(link.path)
    if (not match or link.scheme not in {"http", "https"} or link.netloc != urlsplit(feed.index).netloc):
        return None
    topic = _TOPICS.get(match[1], "行业") if channel == "report" else "公告"
    return dict(channel=channel, source=feed.name, topic=topic, title=title, published_at=day,
                url="https://" + link.netloc + link.path)


def _load_snapshot(path: Path | None, channel: str) -> Snapshot | None:
    # Best effort. The optional cache must not prevent a live request on first
    # launch, on read-only storage, or while a data update holds a write lock.
    if path is None:
        return None
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.3)) as conn:
            row = conn.execute(
                "SELECT sampled, stale, items FROM rail_news_snapshot WHERE channel=? "
                "AND length(CAST(items AS BLOB)) <= 524288", (channel,),
            ).fetchone()
        if not row or not 0 <= _now() - row[0] < _STALE_TTL:
            return None
        items = json.loads(row[2])
        if not isinstance(items, list) or not 1 <= len(items) <= 512:
            return None
        # Revalidate the article path and restore attribution from the fixed provider.
        rows = tuple(_headline(channel, *item) for item in items if isinstance(item, list) and len(item) == 3)
        if len(rows) == len(items) and all(rows):
            return Snapshot(rows, row[0], bool(row[1]))
    except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
        pass
    return None


def _save_snapshot(path: Path | None, channel: str, snapshot: Snapshot) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.3)) as conn, conn:
            if snapshot.stale:
                # A slower failure cannot mark another process's newer result stale.
                conn.execute("UPDATE rail_news_snapshot SET stale=1 WHERE channel=? AND sampled=?",
                             (channel, snapshot.sampled))
                return
            items = [[r["title"], r["published_at"], r["url"]] for r in snapshot.headlines]
            payload = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
            if len(items) > 512 or len(payload.encode()) > 512 * 1024:
                return
            conn.execute("CREATE TABLE IF NOT EXISTS rail_news_snapshot ("
                         "channel TEXT PRIMARY KEY, sampled REAL NOT NULL, stale INTEGER NOT NULL, items TEXT NOT NULL)")
            conn.execute("INSERT INTO rail_news_snapshot(channel,sampled,stale,items) VALUES (?,?,0,?) "
                         "ON CONFLICT(channel) DO UPDATE SET sampled=excluded.sampled,stale=0,items=excluded.items "
                         "WHERE sampled <= excluded.sampled OR sampled > ?", (channel, snapshot.sampled, payload, _now()))
    except (OSError, sqlite3.Error, ValueError):
        pass


class _Headlines(HTMLParser):
    """Bind dates to a single list row. Ignore script links, teasers and navigation."""
    def __init__(self, channel: str):
        super().__init__()
        self.feed_info = FEEDS[channel]
        self.channel = channel
        self.rows = []
        self.row = None
        self.in_title = self.in_date = False

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        classes = (attr.get("class") or "").split()
        if ((self.channel == "notice" and tag == "li") or
                (self.channel == "report" and tag == "div" and "details-l" in classes)):
            self.row = {"title": "", "date": "", "url": ""}
            self.in_title = self.in_date = False
        if self.row is None:
            return
        if tag == "a" and not self.row["url"]:
            href = (attr.get("href") or "").strip()
            try:
                url = urljoin(self.feed_info.index, href)
            except ValueError:
                return
            self.row["url"] = url
            self.row["title"] = (attr.get("title") or "").strip()
            self.in_title = not self.row["title"]
        if (tag == "p" and "rq" in classes) or (tag == "span" and "zxdt_time_in" in classes):
            self.in_date = True

    def handle_data(self, data):
        if self.row is None:
            return
        if self.in_title:
            self.row["title"] += data
        if self.in_date:
            self.row["date"] += data

    def handle_comment(self, data):
        if self.row is not None and self.channel == "report" and not self.row["date"]:
            match = _COMMENT_DATE.search(data)
            if match:
                self.row["date"] = match[1]

    def handle_endtag(self, tag):
        if tag == "a":
            self.in_title = False
        if tag in {"p", "span"}:
            self.in_date = False
        if self.row is None or tag != ("li" if self.channel == "notice" else "div"):
            return
        row, self.row = self.row, None
        item = _headline(self.channel, row["title"], row["date"].strip(" ()（）\n\t\r"), row["url"])
        if item:
            self.rows.append(item)


def parse_headlines(channel: str, page: str) -> tuple[dict, ...]:
    parser = _Headlines(channel)
    parser.feed(page)
    parser.close()
    # Old pinned notices remain valid index entries. The date window is applied at read time.
    return tuple(parser.rows)


async def _fetch(channel: str, path: Path | None) -> Snapshot:
    # A slow mobile connection may need most of the budget for a single
    # handshake and read. Only retry an early failure within the same deadline.
    async with asyncio.timeout(_FETCH_TIMEOUT):
        for attempt in range(2):
            try:
                page, truncated = await get_text_ex(
                    FEEDS[channel].index, max_bytes=512 * 1024,
                    headers={"User-Agent": "OpenRailFanAI (+https://github.com/Xiao-John/OpenRailFanAI)"},
                )
                break
            except (httpx.TransportError, TimeoutError):
                if attempt:
                    raise
        if truncated:
            raise ValueError("incomplete feed")
        rows = await asyncio.to_thread(parse_headlines, channel, page)
        if not rows or not any(row["published_at"] <= railway_today().isoformat() for row in rows):
            raise ValueError("unrecognized feed")
    snapshot = Snapshot(rows, _now())
    with _LOCK:
        _LAST_GOOD[channel] = path, snapshot
    await asyncio.to_thread(_save_snapshot, path, channel, snapshot)
    return snapshot


async def _read(channel: str, refresh: bool) -> tuple[Snapshot | None, str]:
    path = await asyncio.to_thread(_cache_path)
    with _LOCK:
        source, cached = _LAST_GOOD.get(channel, (None, None))
    if source != path or not cached or not cached.valid(_STALE_TTL):
        cached = None
    if not cached or not cached.valid(_TTL):
        saved = await asyncio.to_thread(_load_snapshot, path, channel)
        with _LOCK:
            source, latest = _LAST_GOOD.get(channel, (None, None))
            if source == path and latest and latest.valid(_STALE_TTL):
                cached = latest
            if saved and (not cached or saved.sampled > cached.sampled):
                cached = saved
                _LAST_GOOD[channel] = path, saved
    if not refresh and cached and cached.valid(_TTL):
        return cached, "stale" if cached.stale else "cached"
    try:
        return await _FLIGHTS.get((path, channel), lambda: _fetch(channel, path)), "live"
    except (httpx.HTTPError, OSError, ValueError, LookupError, AssertionError):
        # HTMLParser can raise AssertionError for malformed declarations. One broken
        # publisher must not discard the results of the other concurrent read.
        if not cached or not cached.valid(_STALE_TTL):
            return None, "failed"
        stale = replace(cached, stale=True)
        with _LOCK:
            source, latest = _LAST_GOOD.get(channel, (None, None))
            if source == path and latest and latest.sampled > cached.sampled and latest.valid(_STALE_TTL):
                return latest, "stale" if latest.stale else "cached"
            _LAST_GOOD[channel] = path, stale
        await asyncio.to_thread(_save_snapshot, path, channel, stale)
        return stale, "stale"


def _select(rows, today: date, keyword: str, limit: int) -> tuple[list[dict], int]:
    earliest = (today - timedelta(days=_WINDOW_DAYS - 1)).isoformat()
    latest = today.isoformat()
    seen_urls, seen_titles = set(), set()
    selected = []
    for row in sorted(rows, key=lambda item: item["published_at"], reverse=True):
        day = row["published_at"]
        if not earliest <= day <= latest or keyword.casefold() not in row["title"].casefold():
            continue
        identity = (day, "".join(row["title"].split()).casefold())
        if row["url"] in seen_urls or identity in seen_titles:
            continue
        seen_urls.add(row["url"])
        seen_titles.add(identity)
        selected.append(dict(row))
    # Keep the timeline chronological while alternating sources within one day.
    # Three near-identical train notices should not crowd out the day's reporting.
    ordered = []
    for _, group in groupby(selected, key=lambda item: item["published_at"]):
        reports, notices = [], []
        for item in group:
            (notices if item["channel"] == "notice" else reports).append(item)
        for pair in zip_longest(reports, notices):
            ordered.extend(item for item in pair if item is not None)
    return ordered[:limit], len(selected)


class RailNewsTool(Tool):
    name = "rail.news"
    description = "近期铁路行业报道与客运公告，含发布日期、来源与原文链接"

    async def invoke(self, params: dict) -> ToolResult:
        channel = params.get("channel", "all")
        keyword = params.get("keyword", "")
        limit = params.get("limit", 10)
        if (channel not in ("all", *FEEDS) or not isinstance(keyword, str) or len(keyword) > 40 or
                type(limit) is not int or not 1 <= limit <= 20):
            return ToolResult(ok=False, error="请核对新闻栏目、关键词和条数")
        keyword = keyword.strip()
        channels = list(FEEDS) if channel == "all" else [channel]
        results = await asyncio.gather(*(_read(key, params.get("refresh") is True) for key in channels))
        feeds, rows, notices = [], [], []
        for key, (snapshot, state) in zip(channels, results):
            feed = FEEDS[key]
            feeds.append({"channel": key, "source": feed.name, "url": feed.index, "state": state,
                          "fetched_at": snapshot.fetched_at if snapshot else None})
            if snapshot:
                rows.extend(snapshot.headlines)
            if state == "failed":
                notices.append(f"{feed.name}暂时无法读取")
            elif state == "stale":
                notices.append(f"{feed.name}更新失败，显示上次缓存")
        items, total = _select(rows, railway_today(), keyword, limit)
        status = "ok" if items else "empty" if rows else "error"
        if status == "error":
            message = "铁路新闻暂时无法加载，请稍后重试。"
        elif status == "empty":
            message = "已读取的列表中，近 30 天没有匹配的新闻。" if keyword else "已读取的列表中没有近 30 天的新闻。"
        else:
            reports = sum(item["channel"] == "report" for item in items)
            counts = [f"{count} 条{label}" for count, label in
                      ((reports, "行业报道"), (len(items) - reports, "客运公告")) if count]
            message = "本次列出 " + "、".join(counts) + "。点击标题可查看原文。"
        if notices:
            message += "。".join(notices) + "。"
        return ToolResult(
            ok=bool(items), status=status, text=message, error=message if status == "error" else "",
            data={"items": items, "feeds": feeds, "channel": channel, "keyword": keyword,
                  "limit": limit, "partial": bool(notices and rows), "message": message},
            total=total, shown=len(items), truncated=total > len(items),
            fetched_at=max((feed["fetched_at"] or "" for feed in feeds), default=""),
            filters={"keyword": keyword, "channel": channel, "window_days": _WINDOW_DAYS},
            sources=[item["url"] for item in items] or [feed["url"] for feed in feeds],
        )
