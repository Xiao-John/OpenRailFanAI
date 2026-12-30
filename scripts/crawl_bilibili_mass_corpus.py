#!/usr/bin/env python3
"""Mass-route Bilibili railway knowledge corpus crawler (Articles + Videos/Subtitles/Top Comments).

Designed to complement RailFanLM's academic/journal corpus (`oss://railfanlm-cn-bff9235a9b/round2/`)
by collecting high-signal public railfan & commuter knowledge under `oss://railfanlm-cn-bff9235a9b/mass/`:
  - Bilibili Articles / Opus (专栏长文): EMU reviews, timetable interpretations, trip reports, rail lore, photo spots.
  - Bilibili Videos (视频知识包): Title + description + CC/AI subtitles + high-value top comments.

Features:
  - Pure `httpx` + official WBI request signing (zero heavy dependencies; runs identically on macOS and Ubuntu ECS).
  - Resumable JSONL state + SHA-256 content deduplication.
  - Unified JSONL schema aligned with `round2/corpus.jsonl.gz`.
  - Built-in periodic gzip & Aliyun OSS upload (`aliyun oss cp`) so auto-releasing ECS never loses progress.

Auth (never commit cookies to git):
  export BILI_SESSDATA="..."
  export BILI_BILI_JCT="..."   # optional
  export BILI_BUVID3="..."     # optional (auto-fetched via SPI if omitted)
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

# Curated mass-route railway query bank grouped by semantic category
MASS_QUERY_BANK: list[tuple[str, str]] = [
    # 1. 动车组与机车大众科普 / 实乘测评
    ("emu_review", "CR400BF-S 测评"),
    ("emu_review", "CR400AF-S 测评"),
    ("emu_review", "CR450 动车组 科普"),
    ("emu_review", "CR400BF-Z 智能复兴号"),
    ("emu_review", "CR400AF-Z 龙凤呈祥"),
    ("emu_review", "CR300BF 蓝暖男"),
    ("emu_review", "CR300AF 蓝妹妹"),
    ("emu_review", "CR200J 绿巨人 测评"),
    ("emu_review", "CR200J3-C 动卧"),
    ("emu_review", "CRH380A CRH380B 区别"),
    ("emu_review", "CRH2A CRH1A 科普"),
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


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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


class BiliClient:
    """Lightweight async Bilibili client with WBI signing and cookie support."""

    def __init__(self, sessdata: str = "", bili_jct: str = "", buvid3: str = "") -> None:
        self.headers = {
            "User-Agent": _BROWSER_UA,
            "Referer": "https://www.bilibili.com/",
            "Origin": "https://www.bilibili.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        self.client = httpx.AsyncClient(follow_redirects=True, headers=self.headers, timeout=20.0)
        self.cookies: dict[str, str] = {}
        if sessdata:
            self.cookies["SESSDATA"] = sessdata
        if bili_jct:
            self.cookies["bili_jct"] = bili_jct
        if buvid3:
            self.cookies["buvid3"] = buvid3
        self.img_key = ""
        self.sub_key = ""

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
        self.client.cookies.update(self.cookies)
        await self.refresh_wbi_keys()

    async def refresh_wbi_keys(self) -> None:
        r = await self.client.get("https://api.bilibili.com/x/web-interface/nav")
        wbi_img = ((r.json() or {}).get("data") or {}).get("wbi_img") or {}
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
        cleaned = {
            k: "".join(ch for ch in v if ch not in "!'()*")
            for k, v in signed.items()
        }
        query = urlencode(cleaned)
        signed["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
        return signed

    async def search_type(self, keyword: str, search_type: str, page: int = 1, order: str = "totalrank") -> list[dict[str, Any]]:
        params = self.sign_wbi({
            "search_type": search_type,
            "keyword": keyword,
            "page": page,
            "order": order,
        })
        r = await self.client.get("https://api.bilibili.com/x/web-interface/wbi/search/type", params=params)
        if r.status_code == 200:
            payload = r.json()
            if payload.get("code") == 0:
                res = (payload.get("data") or {}).get("result") or []
                if res:
                    return res
        # Fallback to classic search endpoint (more permissive for anonymous video/article search)
        r2 = await self.client.get(
            "https://api.bilibili.com/x/web-interface/search/type",
            params={"search_type": search_type, "keyword": keyword, "page": page},
        )
        if r2.status_code != 200:
            raise RuntimeError(f"HTTP {r2.status_code}")
        payload2 = r2.json()
        if payload2.get("code") != 0:
            raise RuntimeError(f"API code={payload2.get('code')} msg={payload2.get('message')}")
        return (payload2.get("data") or {}).get("result") or []

    async def fetch_article_text(self, cv_id: int) -> tuple[str, dict[str, Any]]:
        url = f"https://www.bilibili.com/read/cv{cv_id}/"
        for attempt in range(3):
            try:
                r = await self.client.get(url, headers={**self.headers, "Accept": "text/html,application/xhtml+xml"})
                if r.status_code in (412, 429):
                    await asyncio.sleep(5 * (attempt + 1))
                    continue
                if r.status_code != 200:
                    return "", {}
                m = _INITIAL_STATE_RE.search(r.text)
                if not m:
                    return "", {}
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

        # Fetch CC / AI subtitles (requires SESSDATA for AI subtitles)
        subtitle_text = ""
        try:
            sp = self.sign_wbi({"aid": aid, "cid": cid})
            pr = await self.client.get("https://api.bilibili.com/x/player/wbi/v2", params=sp)
            if pr.status_code == 200:
                sub_list = (((pr.json() or {}).get("data") or {}).get("subtitle") or {}).get("subtitles") or []
                chosen = None
                for sub in sub_list:
                    lan = str(sub.get("lan") or "")
                    if lan.startswith("zh") or "zh" in lan:
                        chosen = sub
                        break
                if chosen is None and sub_list:
                    chosen = sub_list[0]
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

        # Fetch top high-value comments (railfan explanations, corrections, pinned notes)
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
    """Merge short Bilibili subtitle cues into readable paragraphs."""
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


def load_existing_state(jsonl_path: Path) -> tuple[set[str], set[str]]:
    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()
    if not jsonl_path.exists():
        return seen_ids, seen_hashes
    with jsonl_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if obj.get("doc_id"):
                    seen_ids.add(str(obj["doc_id"]))
                if obj.get("text_sha256"):
                    seen_hashes.add(str(obj["text_sha256"]))
            except Exception:
                continue
    return seen_ids, seen_hashes


def _upload_file_oss(local_file: Path, oss_uri: str, oss_endpoint: str, ram_role: str = "") -> bool:
    if ram_role:
        try:
            import oss2
            from oss2.credentials import EnvironmentVariableCredentialsProvider  # noqa: F401
            # Fetch STS credentials from Aliyun ECS Instance Metadata Service
            meta_url = f"http://100.100.100.200/latest/meta-data/ram/security-credentials/{ram_role}"
            creds = httpx.get(meta_url, timeout=5.0).json()
            auth = oss2.StsAuth(creds["AccessKeyId"], creds["AccessKeySecret"], creds["SecurityToken"])
            without_scheme = oss_uri.replace("oss://", "", 1)
            bucket_name, key = without_scheme.split("/", 1)
            bucket = oss2.Bucket(auth, oss_endpoint, bucket_name)
            bucket.put_object_from_file(key, str(local_file))
            return True
        except Exception as exc:
            print(f"[WARN] oss2 STS upload failed for {local_file.name}: {exc}", file=sys.stderr, flush=True)
            return False

    cmd = [
        "aliyun", "oss", "cp", str(local_file), oss_uri,
        "--endpoint", oss_endpoint, "-f",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"[WARN] OSS CLI upload failed for {local_file.name}: {res.stderr.strip()}", file=sys.stderr, flush=True)
        return False
    return True


def sync_to_oss(out_dir: Path, oss_prefix: str, oss_endpoint: str, ram_role: str = "") -> None:
    if not oss_prefix:
        return
    jsonl_path = out_dir / "corpus.jsonl"
    if not jsonl_path.exists():
        return
    gz_path = out_dir / "corpus.jsonl.gz"
    manifest_path = out_dir / "manifest.json"

    docs = 0
    total_chars = 0
    total_tokens = 0
    by_source: dict[str, int] = {}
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
                s = str(obj.get("source") or "unknown")
                c = str(obj.get("category") or "unknown")
                by_source[s] = by_source.get(s, 0) + 1
                by_category[c] = by_category.get(c, 0) + 1
            except Exception:
                continue

    manifest = {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "docs": docs,
        "total_chars": total_chars,
        "est_tokens": total_tokens,
        "by_source": by_source,
        "by_category": by_category,
        "oss_prefix": oss_prefix,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    prefix = oss_prefix.rstrip("/")
    for local_file, remote_name in [(gz_path, "corpus.jsonl.gz"), (manifest_path, "manifest.json")]:
        ok = _upload_file_oss(local_file, f"{prefix}/{remote_name}", oss_endpoint, ram_role=ram_role)
        if ok:
            print(
                f"[OSS] Synced {remote_name} -> {prefix}/{remote_name} "
                f"(docs={docs}, chars={total_chars:,}, est_tokens={total_tokens:,})",
                flush=True,
            )


async def run_crawl(args: argparse.Namespace) -> None:
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "corpus.jsonl"

    sessdata = os.environ.get("BILI_SESSDATA", "").strip()
    bili_jct = os.environ.get("BILI_BILI_JCT", "").strip()
    buvid3 = os.environ.get("BILI_BUVID3", "").strip()
    if not sessdata:
        print("[WARN] BILI_SESSDATA 未设置：专栏正文和视频 AI 字幕可能受限。", file=sys.stderr, flush=True)

    seen_ids, seen_hashes = load_existing_state(jsonl_path)
    queries = list(MASS_QUERY_BANK)
    if args.categories:
        allowed = {c.strip() for c in args.categories.split(",") if c.strip()}
        queries = [(cat, q) for cat, q in queries if cat in allowed]
    if args.max_queries > 0:
        queries = queries[: args.max_queries]

    print(
        f"[INFO] Start mass-route Bilibili crawl | dir={out_dir} | existing={len(seen_ids)} docs | "
        f"queries={len(queries)} | modes={args.modes} | has_cookie={bool(sessdata)}",
        flush=True,
    )

    modes = {m.strip() for m in args.modes.split(",") if m.strip()}
    bili = BiliClient(sessdata=sessdata, bili_jct=bili_jct, buvid3=buvid3)
    await bili.init_session()

    new_docs = 0
    article_queue: dict[int, tuple[str, str, dict[str, Any]]] = {}
    video_queue: dict[str, tuple[str, str, dict[str, Any]]] = {}

    try:
        # Phase 1: Discovery
        for cat, q in queries:
            if "article" in modes:
                for page in range(1, args.article_pages + 1):
                    try:
                        rows = await bili.search_type(q, "article", page=page)
                    except Exception as exc:
                        print(f"[WARN] Article search failed ({q} p{page}): {exc}", file=sys.stderr, flush=True)
                        await asyncio.sleep(args.delay * 2)
                        break
                    if not rows:
                        break
                    added = 0
                    for r in rows:
                        try:
                            cv_id = int(r["id"])
                        except Exception:
                            continue
                        doc_id = make_doc_id(f"bilibili:article:cv{cv_id}")
                        if doc_id in seen_ids or cv_id in article_queue:
                            continue
                        pub_ts = int(r.get("pub_time") or 0)
                        pub_year = datetime.fromtimestamp(pub_ts, tz=timezone.utc).year if pub_ts else 0
                        if args.min_year and pub_year and pub_year < args.min_year:
                            continue
                        article_queue[cv_id] = (cat, q, r)
                        added += 1
                    print(f"  [DISC-ART] {q} p{page}: {len(rows)} hits, +{added} queued (total={len(article_queue)})", flush=True)
                    await asyncio.sleep(args.delay + random.uniform(0.2, 0.6))

            if "video" in modes:
                for page in range(1, args.video_pages + 1):
                    try:
                        rows = await bili.search_type(q, "video", page=page)
                    except Exception as exc:
                        print(f"[WARN] Video search failed ({q} p{page}): {exc}", file=sys.stderr, flush=True)
                        await asyncio.sleep(args.delay * 2)
                        break
                    if not rows:
                        break
                    added = 0
                    for r in rows:
                        bvid = str(r.get("bvid") or "").strip()
                        if not bvid:
                            continue
                        doc_id = make_doc_id(f"bilibili:video:{bvid}")
                        if doc_id in seen_ids or bvid in video_queue:
                            continue
                        pub_ts = int(r.get("pubdate") or 0)
                        pub_year = datetime.fromtimestamp(pub_ts, tz=timezone.utc).year if pub_ts else 0
                        if args.min_year and pub_year and pub_year < args.min_year:
                            continue
                        play = int(r.get("play") or 0) if str(r.get("play") or "").isdigit() else 0
                        if play < args.min_video_views:
                            continue
                        video_queue[bvid] = (cat, q, r)
                        added += 1
                    print(f"  [DISC-VID] {q} p{page}: {len(rows)} hits, +{added} queued (total={len(video_queue)})", flush=True)
                    await asyncio.sleep(args.delay + random.uniform(0.2, 0.6))

        print(f"[INFO] Discovery done: {len(article_queue)} articles, {len(video_queue)} videos.", flush=True)

        # Phase 2A: Fetch Articles
        art_items = list(article_queue.items())
        if args.max_articles > 0:
            art_items = art_items[: args.max_articles]

        consec_err = 0
        with jsonl_path.open("a", encoding="utf-8") as out_f:
            for idx, (cv_id, (cat, q, meta_row)) in enumerate(art_items, start=1):
                txt, info = await bili.fetch_article_text(cv_id)
                if not txt or len(txt) < args.min_chars:
                    consec_err += 1
                    if consec_err >= args.max_consecutive_errors:
                        print(f"[WARN] Article fetch hit {consec_err} consecutive empties, moving on.", file=sys.stderr, flush=True)
                        break
                    await asyncio.sleep(args.delay * 2)
                    continue
                consec_err = 0
                h = text_sha256(txt)
                if h in seen_hashes:
                    continue
                seen_hashes.add(h)

                title = strip_to_plain_text(str(info.get("title") or meta_row.get("title") or ""))
                author = str(info.get("author") or meta_row.get("author") or "")
                pub_ts = int(info.get("pub_ts") or meta_row.get("pub_time") or 0)
                doc_id = make_doc_id(f"bilibili:article:cv{cv_id}")
                rec = {
                    "doc_id": doc_id,
                    "raw_id": f"cv{cv_id}",
                    "title": title,
                    "source": "bilibili_article",
                    "url": f"https://www.bilibili.com/read/cv{cv_id}",
                    "group": "railfan_article",
                    "category": cat,
                    "query": q,
                    "author": author,
                    "pub_time": datetime.fromtimestamp(pub_ts, tz=timezone.utc).strftime("%Y-%m-%d") if pub_ts else "",
                    "views": int(meta_row.get("view") or 0),
                    "likes": int(meta_row.get("like") or 0),
                    "lang": "zh",
                    "chars": len(txt),
                    "tokens": estimate_tokens(txt),
                    "text_sha256": h,
                    "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "text": txt,
                }
                out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                out_f.flush()
                seen_ids.add(doc_id)
                new_docs += 1
                if new_docs % args.sync_every == 0:
                    sync_to_oss(out_dir, args.oss_prefix, args.oss_endpoint, ram_role=args.ecs_ram_role)
                if idx % 15 == 0 or idx == len(art_items):
                    print(f"  [ART] {idx}/{len(art_items)} | new_total={new_docs} | last=cv{cv_id} ({len(txt)} chars)", flush=True)
                await asyncio.sleep(args.delay + random.uniform(0.3, 0.7))

            # Phase 2B: Fetch Videos (Subtitles + Top Comments + Desc)
            vid_items = list(video_queue.items())
            if args.max_videos > 0:
                vid_items = vid_items[: args.max_videos]

            consec_err = 0
            for idx, (bvid, (cat, q, meta_row)) in enumerate(vid_items, start=1):
                bundle = await bili.fetch_video_bundle(bvid)
                if not bundle:
                    consec_err += 1
                    if consec_err >= args.max_consecutive_errors:
                        print(f"[WARN] Video fetch hit {consec_err} consecutive failures, stopping.", file=sys.stderr, flush=True)
                        break
                    await asyncio.sleep(args.delay * 2)
                    continue
                consec_err = 0
                txt = bundle["text"]
                # Keep videos that have subtitle OR rich comments/description
                if len(txt) < args.min_video_chars or (not bundle["has_subtitle"] and bundle["top_comments_count"] < 2):
                    await asyncio.sleep(args.delay * 0.6)
                    continue
                h = text_sha256(txt)
                if h in seen_hashes:
                    continue
                seen_hashes.add(h)

                doc_id = make_doc_id(f"bilibili:video:{bvid}")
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
                    "text_sha256": h,
                    "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "text": txt,
                }
                out_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                out_f.flush()
                seen_ids.add(doc_id)
                new_docs += 1
                if new_docs % args.sync_every == 0:
                    sync_to_oss(out_dir, args.oss_prefix, args.oss_endpoint, ram_role=args.ecs_ram_role)
                if idx % 15 == 0 or idx == len(vid_items):
                    print(
                        f"  [VID] {idx}/{len(vid_items)} | new_total={new_docs} | last={bvid} "
                        f"(sub={bundle['subtitle_chars']}c, cmts={bundle['top_comments_count']})",
                        flush=True,
                    )
                await asyncio.sleep(args.delay + random.uniform(0.3, 0.7))
    finally:
        await bili.aclose()

    sync_to_oss(out_dir, args.oss_prefix, args.oss_endpoint, ram_role=args.ecs_ram_role)
    print(f"[DONE] Mass-route crawl finished: +{new_docs} new docs (total={len(seen_ids)}).", flush=True)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output-dir", default="/tmp/railfanlm_mass", help="Local working directory for corpus.jsonl & gz")
    p.add_argument("--modes", default="article,video", help="Comma-separated modes: article,video")
    p.add_argument("--categories", default="", help="Optional filter on MASS_QUERY_BANK categories")
    p.add_argument("--max-queries", type=int, default=0, help="Limit number of queries (0 = all 80+ queries)")
    p.add_argument("--article-pages", type=int, default=2, help="Search pages per query for articles")
    p.add_argument("--video-pages", type=int, default=2, help="Search pages per query for videos")
    p.add_argument("--max-articles", type=int, default=0, help="Max articles to fetch (0 = unlimited)")
    p.add_argument("--max-videos", type=int, default=0, help="Max videos to fetch (0 = unlimited)")
    p.add_argument("--min-year", type=int, default=2021, help="Skip items older than year")
    p.add_argument("--min-chars", type=int, default=150, help="Min chars for an article")
    p.add_argument("--min-video-chars", type=int, default=220, help="Min chars for a video knowledge bundle")
    p.add_argument("--min-video-views", type=int, default=2000, help="Min video view count")
    p.add_argument("--delay", type=float, default=1.8, help="Base delay seconds between requests")
    p.add_argument("--max-consecutive-errors", type=int, default=8, help="Stop channel after N consecutive failures")
    p.add_argument("--sync-every", type=int, default=40, help="Upload gzipped corpus + manifest to OSS every N new docs")
    p.add_argument("--oss-prefix", default="", help="OSS target prefix, e.g. oss://railfanlm-cn-bff9235a9b/mass/bili_v1")
    p.add_argument("--oss-endpoint", default="https://oss-cn-hangzhou.aliyuncs.com", help="OSS endpoint URL")
    p.add_argument("--ecs-ram-role", default="", help="Optional Aliyun ECS RAM role name for keyless STS OSS uploads")
    args = p.parse_args()
    asyncio.run(run_crawl(args))


if __name__ == "__main__":
    main()
