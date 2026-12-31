#!/usr/bin/env python3
"""Mass-route Bilibili railway knowledge corpus crawler (interleaved discover-and-fetch + cross-source dedup).

Improvements over v1:
  - Interleaved page-by-page discovery & body fetch (harvests full texts immediately before rate limits).
  - Multi-layer dedup via `corpus_dedup.DedupIndex` (doc_id + raw SHA-256 + normalized SHA-256 + 64-bit SimHash LSH).
  - Optional seeding from existing OSS corpora (`--seed-files` or `--seed-oss`) to dedup against GPT's `round2` & prior runs.
  - Supports `--cookie-file` (0600 temp file, never logged/uploaded) for AI subtitles & higher search quota.
  - Safe backoff on HTTP 412/429 & API -352/-412; periodic gzip + manifest sync to OSS.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import gzip
import hashlib
import html as html_lib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlencode

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from corpus_dedup import DedupIndex  # noqa: E402

_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

_INITIAL_STATE_RE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\});\s*(?:\(function|</script>)", re.S)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

MASS_QUERY_BANK: list[tuple[str, str]] = [
    # 1. 动车组与机车大众科普 / 实乘测评
    ("emu_review", "CR400BF-S 测评"),
    ("emu_review", "CR400AF-S 测评"),
    ("emu_review", "CR450 动车组 科普"),
    ("emu_review", "CR400BF-Z 智能复兴号"),
    ("emu_review", "CR400AF-Z 龙凤呈祥"),
    ("emu_review", "CR400BF-GZ 高寒"),
    ("emu_review", "CR300BF 蓝暖男"),
    ("emu_review", "CR300AF 蓝妹妹"),
    ("emu_review", "CR200J 绿巨人 测评"),
    ("emu_review", "CR200J3-C 动卧"),
    ("emu_review", "CR200J1-C 测评"),
    ("emu_review", "CRH380A CRH380B 区别"),
    ("emu_review", "CRH380D 科普"),
    ("emu_review", "CRH2A CRH1A 科普"),
    ("emu_review", "CRH5A 科普"),
    ("emu_review", "CRH6 城际 动车组"),
    ("emu_review", "复兴号 车型 区别 科普"),
    ("emu_review", "和谐号 复兴号 区别"),
    ("emu_review", "优选一等座 体验 测评"),
    ("emu_review", "高铁 商务座 体验"),
    ("emu_review", "动卧 纵向卧铺 体验"),
    ("emu_review", "普速 25T 25K 25G 客车 区别"),
    ("emu_review", "韶山 电力机车 科普"),
    ("emu_review", "东风 内燃机车 科普"),
    ("emu_review", "HXD3D HXD1D 机车 科普"),
    ("emu_review", "FXD1 FXD3 复兴型机车"),
    # 2. 大众出行实战 / 12306 / 选座 / 票价 / 换乘 / 运转
    ("travel_guide", "12306 候补 技巧 攻略"),
    ("travel_guide", "高铁 选座 攻略 靠窗"),
    ("travel_guide", "高铁 浮动票价 折扣 规律"),
    ("travel_guide", "铁路 中转换乘 攻略 快捷换乘"),
    ("travel_guide", "同城换乘 火车 攻略"),
    ("travel_guide", "高铁 静音车厢 体验"),
    ("travel_guide", "高铁 餐车 测评 12306 外卖"),
    ("travel_guide", "火车 卧铺 选铺 软卧 硬卧 攻略"),
    ("travel_guide", "绿皮车 长途 运转 游记"),
    ("travel_guide", "跨局 普速 运转 游记"),
    ("travel_guide", "高铁 环线 运转 体验"),
    ("travel_guide", "铁路 积分 兑换 攻略"),
    ("travel_guide", "动车组 选车 避坑 指南"),
    # 3. 调图解读 / 线路与枢纽 / 车次规则
    ("timetable_line", "国铁 调图 解读"),
    ("timetable_line", "全国铁路 季度调图 分析"),
    ("timetable_line", "国铁 车次 改号 规则"),
    ("timetable_line", "火车 车次 编号 含义 科普"),
    ("timetable_line", "铁路局 管辖 划分 科普"),
    ("timetable_line", "动车所 动车段 配属 科普"),
    ("timetable_line", "京沪高铁 运转 线路 科普"),
    ("timetable_line", "京广高铁 线路 科普"),
    ("timetable_line", "沪昆高铁 线路 科普"),
    ("timetable_line", "西成高铁 大坡道 科普"),
    ("timetable_line", "郑渝高铁 线路 科普"),
    ("timetable_line", "青藏铁路 运转 科普"),
    ("timetable_line", "成昆铁路 新成昆 科普"),
    ("timetable_line", "贵南高铁 线路 科普"),
    ("timetable_line", "沪苏湖高铁 杭温高铁 解读"),
    ("timetable_line", "福厦高铁 跨海大桥 科普"),
    ("timetable_line", "兰新高铁 线路 科普"),
    ("timetable_line", "京哈高铁 高寒动车组"),
    ("timetable_line", "池黄高铁 宣绩高铁 解读"),
    ("timetable_line", "集大原高铁 线路 解读"),
    ("timetable_line", "包银高铁 渝昆高铁 科普"),
    # 4. 车迷文化 / 热梗 / 大众铁路常识问答
    ("railfan_culture", "火车迷 黑话 术语 科普"),
    ("railfan_culture", "铁道迷 梗 盘点"),
    ("railfan_culture", "运转 术语 交路 套跑 科普"),
    ("railfan_culture", "动车组 重联 解编 科普"),
    ("railfan_culture", "高铁 过分相 断电 科普"),
    ("railfan_culture", "为什么高铁晚上不开 天窗 科普"),
    ("railfan_culture", "高铁 晚点 原因 调度 科普"),
    ("railfan_culture", "铁路 信号灯 闭塞 科普"),
    ("railfan_culture", "铁路 展线 螺旋隧道 科普"),
    ("railfan_culture", "火车 换挂 机车 科普"),
    ("railfan_culture", "铁道 拍车 安全 规范"),
    # 5. 热门枢纽车站攻略与拍车机位
    ("station_spot", "北京南站 换乘 攻略"),
    ("station_spot", "上海虹桥站 换乘 攻略"),
    ("station_spot", "广州南站 换乘 攻略"),
    ("station_spot", "南京南站 换乘 攻略"),
    ("station_spot", "杭州东站 换乘 攻略"),
    ("station_spot", "成都东站 换乘 攻略"),
    ("station_spot", "重庆北站 重庆西站 区别"),
    ("station_spot", "武汉站 汉口站 武昌站 区别"),
    ("station_spot", "西安北站 郑州东站 攻略"),
    ("station_spot", "北京 拍火车 机位"),
    ("station_spot", "上海 拍火车 机位"),
    ("station_spot", "广州 深圳 拍火车 机位"),
    ("station_spot", "南京 杭州 拍火车 机位"),
    ("station_spot", "成都 重庆 拍火车 机位"),
    ("station_spot", "武汉 长沙 拍火车 机位"),
    ("station_spot", "西安 郑州 拍火车 机位"),
    ("station_spot", "天津 济南 青岛 拍火车 机位"),
    ("station_spot", "沈阳 哈尔滨 拍火车 机位"),
    # 6. 中国铁路历史与大众专题
    ("rail_history", "中国高铁 发展史 科普"),
    ("rail_history", "中国铁路 六次大提速 历史"),
    ("rail_history", "老火车站 历史 变迁"),
    ("rail_history", "京张铁路 智能京张 科普"),
    ("rail_history", "绿皮车 历史 演变 科普"),
]


def strip_to_plain_text(raw: str) -> str:
    s = html_lib.unescape(raw or "")
    s = _MD_IMG_RE.sub("", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _HTML_TAG_RE.sub("", s)
    s = _URL_RE.sub("", s)
    lines = [_MULTI_SPACE_RE.sub(" ", ln).strip() for ln in s.splitlines()]
    s = "\n".join(ln for ln in lines if ln)
    return _MULTI_NL_RE.sub("\n\n", s).strip()


def estimate_tokens(text: str) -> int:
    cjk = len(_CJK_RE.findall(text))
    other = max(0, len(text) - cjk)
    return max(1, int(cjk * 0.65 + other * 0.28))


def make_doc_id(canonical_key: str) -> str:
    return hashlib.sha256(canonical_key.encode("utf-8")).hexdigest()[:24]


def _extract_nodes_text(text_obj: dict[str, Any]) -> str:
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


def extract_opus_text(opus_info: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    parts: list[str] = []
    meta: dict[str, Any] = {}
    item = opus_info.get("item") if isinstance(opus_info, dict) else None
    if not isinstance(item, dict):
        item = opus_info if isinstance(opus_info, dict) else {}
    for mod in item.get("modules") or []:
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


def load_cookie_values(cookie_file: str) -> tuple[str, str, str]:
    sd = os.environ.get("BILI_SESSDATA", "").strip()
    jct = os.environ.get("BILI_BILI_JCT", "").strip()
    b3 = os.environ.get("BILI_BUVID3", "").strip()
    if cookie_file and Path(cookie_file).exists():
        raw = Path(cookie_file).read_text(encoding="utf-8", errors="replace").strip()
        if "SESSDATA=" in raw:
            for part in re.split(r"[;\n]+", raw):
                if "=" not in part:
                    continue
                k, v = (x.strip() for x in part.split("=", 1))
                if k == "SESSDATA" and not sd:
                    sd = v
                elif k == "bili_jct" and not jct:
                    jct = v
                elif k == "buvid3" and not b3:
                    b3 = v
        elif raw:
            sd = sd or raw.strip().strip('"\'`')
    return sd, jct, b3


class BiliClient:
    """Lightweight async Bilibili client with WBI signing, cookie header support, and rate-limit backoff."""

    def __init__(self, sessdata: str = "", bili_jct: str = "", buvid3: str = "") -> None:
        self.headers: dict[str, str] = {
            "User-Agent": _BROWSER_UA,
            "Referer": "https://www.bilibili.com/",
            "Origin": "https://www.bilibili.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        self.cookies: dict[str, str] = {}
        if sessdata:
            self.cookies["SESSDATA"] = sessdata
        if bili_jct:
            self.cookies["bili_jct"] = bili_jct
        if buvid3:
            self.cookies["buvid3"] = buvid3
        self.client = httpx.AsyncClient(follow_redirects=True, headers=self.headers, timeout=20.0)
        self.img_key = ""
        self.sub_key = ""
        self.is_login = False

    def _cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items() if v)

    async def init_session(self) -> None:
        if "buvid3" not in self.cookies:
            try:
                r = await self.client.get("https://api.bilibili.com/x/frontend/finger/spi")
                data = (r.json() or {}).get("data") or {}
                if data.get("b_3"):
                    self.cookies["buvid3"] = str(data["b_3"])
                if data.get("b_4"):
                    self.cookies["buvid4"] = str(data["b_4"])
            except Exception:
                pass
        if self.cookies:
            self.headers["Cookie"] = self._cookie_header()
            self.client.headers["Cookie"] = self._cookie_header()
        await self.refresh_wbi_keys()

    async def refresh_wbi_keys(self) -> None:
        r = await self.client.get("https://api.bilibili.com/x/web-interface/nav")
        j = r.json() or {}
        d = j.get("data") or {}
        self.is_login = bool(d.get("isLogin"))
        wbi_img = d.get("wbi_img") or {}
        img_url = str(wbi_img.get("img_url") or "")
        sub_url = str(wbi_img.get("sub_url") or "")
        self.img_key = img_url.rsplit("/", 1)[-1].split(".")[0] if img_url else ""
        self.sub_key = sub_url.rsplit("/", 1)[-1].split(".")[0] if sub_url else ""

    def sign_wbi(self, params: dict[str, Any]) -> dict[str, Any]:
        orig = self.img_key + self.sub_key
        if len(orig) < 64:
            return params
        mixin_key = "".join(orig[i] for i in _MIXIN_KEY_ENC_TAB)[:32]
        signed = {k: str(v) for k, v in params.items()}
        signed["wts"] = str(int(time.time()))
        signed = dict(sorted(signed.items()))
        cleaned = {k: "".join(ch for ch in v if ch not in "!'()*") for k, v in signed.items()}
        query = urlencode(cleaned)
        signed["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
        return signed

    async def search_type(self, keyword: str, search_type: str, page: int = 1, order: str = "totalrank") -> list[dict[str, Any]]:
        for attempt in range(3):
            params = self.sign_wbi({
                "search_type": search_type,
                "keyword": keyword,
                "page": page,
                "order": order,
            })
            r = await self.client.get("https://api.bilibili.com/x/web-interface/wbi/search/type", params=params)
            if r.status_code in (412, 429):
                wait = 20 * (attempt + 1)
                print(f"  [BACKOFF] search HTTP {r.status_code} ({keyword} p{page}), sleep {wait}s", flush=True)
                await asyncio.sleep(wait)
                continue
            if r.status_code == 200:
                payload = r.json()
                code = payload.get("code")
                if code == 0:
                    res = (payload.get("data") or {}).get("result") or []
                    if res:
                        return res
                    break
                if code in (-352, -412):
                    wait = 25 * (attempt + 1)
                    print(f"  [BACKOFF] search API code={code} ({keyword} p{page}), sleep {wait}s", flush=True)
                    await asyncio.sleep(wait)
                    continue
        # Fallback classic search endpoint
        r2 = await self.client.get(
            "https://api.bilibili.com/x/web-interface/search/type",
            params={"search_type": search_type, "keyword": keyword, "page": page},
        )
        if r2.status_code in (412, 429):
            raise RuntimeError(f"HTTP {r2.status_code}")
        if r2.status_code != 200:
            raise RuntimeError(f"HTTP {r2.status_code}")
        payload2 = r2.json()
        if payload2.get("code") != 0:
            raise RuntimeError(f"API code={payload2.get('code')} msg={payload2.get('message')}")
        return (payload2.get("data") or {}).get("result") or []

    async def fetch_article_text(self, cv_id: int) -> tuple[str, dict[str, Any], int]:
        """Return (text, meta, http_status)."""
        url = f"https://www.bilibili.com/read/cv{cv_id}/"
        for attempt in range(3):
            try:
                r = await self.client.get(url, headers={**self.headers, "Accept": "text/html,application/xhtml+xml"})
                if r.status_code in (412, 429):
                    wait = 20 * (attempt + 1)
                    print(f"  [BACKOFF] cv{cv_id} HTTP {r.status_code}, sleep {wait}s", flush=True)
                    await asyncio.sleep(wait)
                    continue
                if r.status_code != 200:
                    return "", {}, r.status_code
                m = _INITIAL_STATE_RE.search(r.text)
                if not m:
                    return "", {}, 200
                state = json.loads(m.group(1))
                if isinstance(state.get("detail"), dict):
                    txt, meta = extract_opus_text(state["detail"])
                    if txt:
                        return txt, meta, 200
                read_info = state.get("readInfo")
                if isinstance(read_info, dict) and read_info.get("content"):
                    txt = strip_to_plain_text(str(read_info["content"]))
                    meta = {
                        "title": str(read_info.get("title") or ""),
                        "author": str((read_info.get("author") or {}).get("name") or ""),
                    }
                    return txt, meta, 200
                return "", {}, 200
            except Exception:
                await asyncio.sleep(3 * (attempt + 1))
        return "", {}, 412

    async def fetch_video_bundle(self, bvid: str) -> dict[str, Any] | None:
        r = await self.client.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid})
        if r.status_code != 200:
            return None
        payload = r.json()
        if payload.get("code") != 0:
            return None
        v = payload.get("data") or {}
        aid = v.get("aid")
        cid = v.get("cid")
        if not aid or not cid:
            return None

        title = strip_to_plain_text(str(v.get("title") or ""))
        desc = strip_to_plain_text(str(v.get("desc") or ""))
        author = str((v.get("owner") or {}).get("name") or "")
        pub_ts = int(v.get("pubdate") or 0)
        stat = v.get("stat") or {}
        views = int(stat.get("view") or 0)
        likes = int(stat.get("like") or 0)
        duration = int(v.get("duration") or 0)

        subtitle_text = ""
        try:
            sp = self.sign_wbi({"aid": aid, "cid": cid})
            pr = await self.client.get("https://api.bilibili.com/x/player/wbi/v2", params=sp)
            if pr.status_code == 200:
                sub_list = (((pr.json() or {}).get("data") or {}).get("subtitle") or {}).get("subtitles") or []
                chosen = next((s for s in sub_list if "zh" in str(s.get("lan") or "")), None) or (sub_list[0] if sub_list else None)
                if chosen and chosen.get("subtitle_url"):
                    sub_url = str(chosen["subtitle_url"])
                    if sub_url.startswith("//"):
                        sub_url = "https:" + sub_url
                    sr = await self.client.get(sub_url)
                    if sr.status_code == 200:
                        body = (sr.json() or {}).get("body") or []
                        lines = [str(seg.get("content") or "").strip() for seg in body if seg.get("content")]
                        subtitle_text = _join_subtitle_lines(lines)
        except Exception:
            pass

        top_comments: list[str] = []
        try:
            cr = await self.client.get(
                "https://api.bilibili.com/x/v2/reply",
                params={"type": 1, "oid": aid, "sort": 2, "ps": 15, "pn": 1},
            )
            if cr.status_code == 200 and (cr.json() or {}).get("code") == 0:
                cdata = (cr.json() or {}).get("data") or {}
                candidates = []
                upper_top = (cdata.get("upper") or {}).get("top")
                if isinstance(upper_top, dict):
                    candidates.append(("置顶", upper_top))
                for rep in cdata.get("replies") or []:
                    if isinstance(rep, dict):
                        candidates.append(("热评", rep))
                seen_c: set[str] = set()
                for tag, rep in candidates:
                    msg = strip_to_plain_text(str((rep.get("content") or {}).get("message") or ""))
                    c_likes = int(rep.get("like") or 0)
                    if len(msg) < 28 or msg in seen_c:
                        continue
                    if tag != "置顶" and c_likes < 5 and len(msg) < 60:
                        continue
                    seen_c.add(msg)
                    top_comments.append(f"[{tag} · {c_likes}赞] {msg}")
                    if len(top_comments) >= 8:
                        break
        except Exception:
            pass

        sections: list[str] = [f"标题：{title}"]
        if desc and len(desc) >= 12 and desc != "-":
            sections.append(f"简介：\n{desc}")
        if subtitle_text:
            sections.append(f"视频字幕正文：\n{subtitle_text}")
        if top_comments:
            sections.append("高赞评论与补充：\n" + "\n".join(top_comments))
        full_text = "\n\n".join(sections).strip()

        return {
            "bvid": bvid,
            "aid": aid,
            "title": title,
            "author": author,
            "pub_time": datetime.fromtimestamp(pub_ts, tz=timezone.utc).strftime("%Y-%m-%d") if pub_ts else "",
            "views": views,
            "likes": likes,
            "duration_sec": duration,
            "has_subtitle": bool(subtitle_text),
            "subtitle_chars": len(subtitle_text),
            "top_comments_count": len(top_comments),
            "text": full_text,
        }

    async def aclose(self) -> None:
        await self.client.aclose()


def _join_subtitle_lines(lines: list[str]) -> str:
    if not lines:
        return ""
    buf: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for ln in lines:
        cleaned = _MULTI_SPACE_RE.sub(" ", ln).strip()
        if not cleaned:
            continue
        cur.append(cleaned)
        cur_len += len(cleaned)
        if cur_len >= 180 or cleaned.endswith(("。", "！", "？", ".", "!", "?")):
            joined = "，".join(cur)
            if not joined.endswith(("。", "！", "？", ".", "!", "?")):
                joined += "。"
            buf.append(joined)
            cur = []
            cur_len = 0
    if cur:
        buf.append("，".join(cur))
    return "\n".join(buf)


def sync_to_oss(
    out_dir: Path,
    oss_prefix: str,
    oss_endpoint: str,
    stats: dict[str, int],
    is_login: bool,
) -> None:
    if not oss_prefix:
        return
    jsonl_path = out_dir / "corpus.jsonl"
    if not jsonl_path.exists():
        return
    gz_path = out_dir / "corpus.jsonl.gz"
    manifest_path = out_dir / "manifest.json"

    docs = total_chars = total_tokens = 0
    by_source: dict[str, int] = {}
    by_category: dict[str, int] = {}
    with_subtitles = 0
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
                s = str(obj.get("source") or "unknown")
                c = str(obj.get("category") or "unknown")
                by_source[s] = by_source.get(s, 0) + 1
                by_category[c] = by_category.get(c, 0) + 1
                if obj.get("has_subtitle"):
                    with_subtitles += 1
            except Exception:
                continue

    manifest = {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "docs": docs,
        "total_chars": total_chars,
        "est_tokens": total_tokens,
        "with_subtitles": with_subtitles,
        "bili_login_active": is_login,
        "by_source": by_source,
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
                f"(docs={docs}, chars={total_chars:,}, est_tokens={total_tokens:,}, dups={stats.get('dup_total', 0)})",
                flush=True,
            )


async def run_crawl(args: argparse.Namespace) -> None:
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "corpus.jsonl"

    dedup = DedupIndex(max_hamming=args.max_hamming, dedup_titles=False)
    for seed_raw in args.seed_files:
        sp = Path(seed_raw)
        if sp.exists():
            n = dedup.seed_file(sp)
            print(f"[DEDUP] Seeded {n:,} docs from {sp}", flush=True)
    if jsonl_path.exists():
        n = dedup.seed_file(jsonl_path)
        print(f"[DEDUP] Resumed {n:,} existing docs from {jsonl_path}", flush=True)

    sd, jct, b3 = load_cookie_values(args.cookie_file)
    bili = BiliClient(sessdata=sd, bili_jct=jct, buvid3=b3)
    await bili.init_session()

    if (args.require_login or (sd and not args.allow_anonymous)) and not bili.is_login:
        await bili.aclose()
        raise SystemExit(
            "[ERROR] Bilibili login check failed (`isLogin=False`, code -101). "
            "Blocked instead of silently degrading to anonymous crawling. "
            "Provide a valid SESSDATA (or pass --allow-anonymous explicitly)."
        )

    queries = list(MASS_QUERY_BANK)
    if args.categories:
        allowed = {c.strip() for c in args.categories.split(",") if c.strip()}
        queries = [(cat, q) for cat, q in queries if cat in allowed]
    if args.shuffle:
        random.shuffle(queries)
    if args.max_queries > 0:
        queries = queries[: args.max_queries]
    modes = {m.strip() for m in args.modes.split(",") if m.strip()}

    print(
        f"[INFO] Start interleaved Bilibili crawl | queries={len(queries)} | modes={sorted(modes)} | "
        f"cookie_provided={bool(sd)} | is_login={bili.is_login} | seeded={dedup.seeded_count}",
        flush=True,
    )

    stats: dict[str, int] = {
        "dup_total": 0,
        "dup_doc_id": 0,
        "dup_exact_raw": 0,
        "dup_exact_norm": 0,
        "dup_near_simhash": 0,
        "skipped_short": 0,
        "rate_limited": 0,
    }
    new_docs = 0
    seen_candidates: set[str] = set()
    consec_412 = 0
    aborted_412 = False

    try:
        with jsonl_path.open("a", encoding="utf-8") as out_f:
            for qi, (cat, q) in enumerate(queries, start=1):
                if aborted_412:
                    break

                # Interleaved Article search -> fetch immediately
                if "article" in modes:
                    for page in range(1, args.article_pages + 1):
                        if aborted_412:
                            break
                        try:
                            rows = await bili.search_type(q, "article", page=page)
                        except Exception as exc:
                            print(f"[WARN] Article search failed ({q} p{page}): {exc}", file=sys.stderr, flush=True)
                            if "412" in str(exc) or "429" in str(exc):
                                stats["rate_limited"] += 1
                                await asyncio.sleep(45)
                            break
                        if not rows:
                            break
                        print(f"[Q {qi}/{len(queries)}] ART '{q}' p{page}: {len(rows)} hits", flush=True)
                        for r in rows:
                            try:
                                cv_id = int(r["id"])
                            except Exception:
                                continue
                            ckey = f"cv{cv_id}"
                            if ckey in seen_candidates:
                                continue
                            seen_candidates.add(ckey)
                            doc_id = make_doc_id(f"bilibili:article:{ckey}")
                            if doc_id in dedup.doc_ids:
                                stats["dup_total"] += 1
                                stats["dup_doc_id"] += 1
                                continue
                            pub_ts = int(r.get("pub_time") or 0)
                            pub_year = datetime.fromtimestamp(pub_ts, tz=timezone.utc).year if pub_ts else 0
                            if args.min_year and pub_year and pub_year < args.min_year:
                                continue

                            txt, info, status = await bili.fetch_article_text(cv_id)
                            if status in (412, 429):
                                stats["rate_limited"] += 1
                                consec_412 += 1
                                if consec_412 >= args.max_consecutive_errors:
                                    print(f"[STOP] 连续 {consec_412} 次触发 412，安全保存并中止专栏通道。", file=sys.stderr, flush=True)
                                    aborted_412 = True
                                    break
                                continue
                            if not txt or len(txt) < args.min_chars:
                                stats["skipped_short"] += 1
                                consec_412 = 0
                                await asyncio.sleep(args.delay * 0.6)
                                continue
                            consec_412 = 0

                            reason, fp, rh, nh = dedup.check_and_add(doc_id=doc_id, text=txt)
                            if reason is not None:
                                stats["dup_total"] += 1
                                stats[f"dup_{reason}"] = stats.get(f"dup_{reason}", 0) + 1
                                continue

                            title = strip_to_plain_text(str(info.get("title") or r.get("title") or ""))
                            author = str(info.get("author") or r.get("author") or "")
                            eff_ts = int(info.get("pub_ts") or pub_ts or 0)
                            rec = {
                                "doc_id": doc_id,
                                "raw_id": ckey,
                                "title": title,
                                "source": "bilibili_article",
                                "url": f"https://www.bilibili.com/read/{ckey}",
                                "group": "railfan_article",
                                "category": cat,
                                "query": q,
                                "author": author,
                                "pub_time": datetime.fromtimestamp(eff_ts, tz=timezone.utc).strftime("%Y-%m-%d") if eff_ts else "",
                                "views": int(r.get("view") or 0),
                                "likes": int(r.get("like") or 0),
                                "lang": "zh",
                                "chars": len(txt),
                                "tokens": estimate_tokens(txt),
                                "text_sha256": rh,
                                "norm_sha256": nh,
                                "simhash64": f"{fp:016x}",
                                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "text": txt,
                            }
                            out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            out_f.flush()
                            new_docs += 1
                            if new_docs % args.sync_every == 0:
                                sync_to_oss(out_dir, args.oss_prefix, args.oss_endpoint, stats, bili.is_login)
                            await asyncio.sleep(args.delay + random.uniform(0.3, 0.9))

                            if args.max_docs > 0 and new_docs >= args.max_docs:
                                aborted_412 = True
                                break
                        await asyncio.sleep(args.delay * 1.4 + random.uniform(0.3, 0.8))

                # Interleaved Video search -> fetch immediately
                if "video" in modes and not aborted_412:
                    for page in range(1, args.video_pages + 1):
                        if aborted_412:
                            break
                        try:
                            rows = await bili.search_type(q, "video", page=page)
                        except Exception as exc:
                            print(f"[WARN] Video search failed ({q} p{page}): {exc}", file=sys.stderr, flush=True)
                            await asyncio.sleep(args.delay * 3)
                            break
                        if not rows:
                            break
                        print(f"[Q {qi}/{len(queries)}] VID '{q}' p{page}: {len(rows)} hits", flush=True)
                        for r in rows:
                            bvid = str(r.get("bvid") or "").strip()
                            if not bvid or bvid in seen_candidates:
                                continue
                            seen_candidates.add(bvid)
                            doc_id = make_doc_id(f"bilibili:video:{bvid}")
                            if doc_id in dedup.doc_ids:
                                stats["dup_total"] += 1
                                stats["dup_doc_id"] += 1
                                continue
                            pub_ts = int(r.get("pubdate") or 0)
                            pub_year = datetime.fromtimestamp(pub_ts, tz=timezone.utc).year if pub_ts else 0
                            if args.min_year and pub_year and pub_year < args.min_year:
                                continue
                            play_raw = str(r.get("play") or "0")
                            play = int(play_raw) if play_raw.isdigit() else 0
                            if play < args.min_video_views:
                                continue

                            bundle = await bili.fetch_video_bundle(bvid)
                            if not bundle:
                                await asyncio.sleep(args.delay * 0.8)
                                continue
                            txt = bundle["text"]
                            if len(txt) < args.min_video_chars or (not bundle["has_subtitle"] and bundle["top_comments_count"] < 2):
                                stats["skipped_short"] += 1
                                await asyncio.sleep(args.delay * 0.6)
                                continue

                            reason, fp, rh, nh = dedup.check_and_add(doc_id=doc_id, text=txt)
                            if reason is not None:
                                stats["dup_total"] += 1
                                stats[f"dup_{reason}"] = stats.get(f"dup_{reason}", 0) + 1
                                continue

                            rec = {
                                "doc_id": doc_id,
                                "raw_id": bvid,
                                "title": bundle["title"],
                                "source": "bilibili_video",
                                "url": f"https://www.bilibili.com/video/{bvid}",
                                "group": "railfan_video",
                                "category": cat,
                                "query": q,
                                "author": bundle["author"],
                                "pub_time": bundle["pub_time"],
                                "views": bundle["views"],
                                "likes": bundle["likes"],
                                "duration_sec": bundle["duration_sec"],
                                "has_subtitle": bundle["has_subtitle"],
                                "subtitle_chars": bundle["subtitle_chars"],
                                "top_comments_count": bundle["top_comments_count"],
                                "lang": "zh",
                                "chars": len(txt),
                                "tokens": estimate_tokens(txt),
                                "text_sha256": rh,
                                "norm_sha256": nh,
                                "simhash64": f"{fp:016x}",
                                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "text": txt,
                            }
                            out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            out_f.flush()
                            new_docs += 1
                            if new_docs % args.sync_every == 0:
                                sync_to_oss(out_dir, args.oss_prefix, args.oss_endpoint, stats, bili.is_login)
                            await asyncio.sleep(args.delay + random.uniform(0.3, 0.9))

                            if args.max_docs > 0 and new_docs >= args.max_docs:
                                aborted_412 = True
                                break
                        await asyncio.sleep(args.delay * 1.4 + random.uniform(0.3, 0.8))
    finally:
        await bili.aclose()

    sync_to_oss(out_dir, args.oss_prefix, args.oss_endpoint, stats, bili.is_login)
    print(f"[DONE] Bilibili crawl finished: +{new_docs} new docs | stats={json.dumps(stats)}", flush=True)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output-dir", default="/tmp/railfanlm_bili")
    p.add_argument("--modes", default="article,video")
    p.add_argument("--categories", default="")
    p.add_argument("--max-queries", type=int, default=0)
    p.add_argument("--shuffle", action="store_true")
    p.add_argument("--article-pages", type=int, default=3)
    p.add_argument("--video-pages", type=int, default=2)
    p.add_argument("--max-docs", type=int, default=0)
    p.add_argument("--min-year", type=int, default=2021)
    p.add_argument("--min-chars", type=int, default=150)
    p.add_argument("--min-video-chars", type=int, default=220)
    p.add_argument("--min-video-views", type=int, default=2000)
    p.add_argument("--delay", type=float, default=2.2)
    p.add_argument("--max-consecutive-errors", type=int, default=6)
    p.add_argument("--max-hamming", type=int, default=3)
    p.add_argument("--sync-every", type=int, default=20)
    p.add_argument("--seed-files", nargs="*", default=[])
    p.add_argument("--cookie-file", default="")
    p.add_argument("--require-login", action="store_true", help="Exit immediately if Bilibili nav isLogin is False")
    p.add_argument("--allow-anonymous", action="store_true", help="Explicitly allow unauthenticated crawling even if a cookie was supplied")
    p.add_argument("--oss-prefix", default="")
    p.add_argument("--oss-endpoint", default="https://oss-cn-hangzhou-internal.aliyuncs.com")
    args = p.parse_args()
    asyncio.run(run_crawl(args))


if __name__ == "__main__":
    main()
