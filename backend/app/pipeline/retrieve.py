"""数据检索层（Agent 工具循环，M3.1）。

根据 intent + 槽位选择数据源工具并调用，收集 {data, sources, tool_trace}。
工具路由（按 intent）：
- photo_spot  -> station.lookup + cnrail.map + emu.routing(担当车组) + photo.spot(本地机位库)
- emu_routing -> emu.routing(担当车组/交路) + train.schedule
- rail_line   -> rail.line(两站间最短径路: 线路序列+车站+里程)
- ticket      -> ticket.query(12306 实时余票) + station.lookup
- schedule    -> train.schedule(实时时刻) + emu.routing + ticket.query
- station     -> station.lookup + cnrail.map（问"大屏/检票口/到发车次"时加 station.screen）
- news/general-> web.search 兜底

注：实时能力统一走 mcp-server-12306（`ticket.query` / `train.schedule`），
`t12306.search_tickets` 仅作为配置了 T12306_BASE 反代时的备选，不再由路由主动调用。

工具调用失败或未启用不影响整体：记录 note，交由生成层如实说明。
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time

from app.config import get_settings
from app.dates import future_railway_date, normalize_date
from app.od import parse_od
from app.pipeline.extract import Slots
from app.pipeline import ticket_answer
from app.pipeline.fare_basis import select as select_fare_basis, CLARIFICATION as FARE_CLARIFICATION
from app.pipeline import service_dispatch
from app.tools import registry
from app.tools import _rt12306 as rt
from app.tools._rt12306 import extract_train_code, is_emu_train_code
from app.tools.base import ToolResult
from app.tools.ticket_snapshot import request_scope
from app.ticket_copy import join_clauses

_log = logging.getLogger("railfan.retrieve")

# 车型/车组号（CR400AF / CRH2A / CR400BFA5054 等）—— 不是站名
_EMU_LIKE_RE = re.compile(r"^(CR|CRH)[0-9A-Za-z\-]*$", re.I)
_MULTI_TRAIN_RE = re.compile(r"(?<![A-Za-z0-9])(?:0?[GDCTZKYSLBNV]\d{1,5}[A-Z]?|\d{1,4}(?=次))(?![A-Za-z0-9])", re.I)
_FARE_RE = re.compile(r"(票价|票多少钱|多少钱|价格|票面价)")

# 站名/电报码类事实词：这类问题即使被判为 knowledge，也必须走站点库精确查表
# （2026-09-14 修复 E01★/E06：'上海虹桥的电报码' 被判知识型 → 只做网页搜索 → 给不出 AOH）
_STATION_FACT_RE = re.compile(r"(电报码|电报|拼音码|站名|车站|站台|几台|几个站台)")

# 车站大屏类问法：这类问题**既不该走 ticket.query（要区间）也不该走 train.schedule（要车次）**，
# 而是"一个车站 + 当日全部到发车次"，只有 station.screen 能答。
# 分强弱两档，避免"G1 今天晚点了吗"这种**车次级**问题被误判成车站级、还附一句无用的缺参说明：
#   强（本身就表明"我要看这个大屏"）：大屏 / 出发屏 / 到达屏 / 车站车次
#   弱（只有识别出具体车站时才值得查）：检票口 / 检票 / 正晚点 / 晚点
_SCREEN_STRONG_RE = re.compile(r"(大屏|出发屏|到达屏|车站车次)")
_SCREEN_WEAK_RE = re.compile(r"(检票口|检票|正晚点|晚点)")


def _is_train_code(v: str | None) -> bool:
    """是否为车次号（兼容 "G1次列车" 这类带后缀写法）。"""
    return extract_train_code(v) is not None


def _station_like(v: str | None) -> bool:
    """粗判"像不像站名"（用于决定能否把 location/target 当作起讫站）。

    背景：早期实现直接 `od = (loc, tgt)`，实测产生
    `ticket.query(from_station=吉林站, to_station=CR400AF)`、`to_station='G1'`
    这类**无效区间查询** —— 既浪费一次外部调用，也会把"查不到"错误地写进可靠性说明。
    这里做保守判断：含车次号 / 车型号 / 长英文串 / 数字的一律不算站名。
    """
    if not v:
        return False
    s = str(v).strip()
    if not (2 <= len(s) <= 8):
        return False
    if _is_train_code(s) or _EMU_LIKE_RE.match(s):
        return False
    if re.search(r"[A-Za-z]{2,}", s):     # 长英文串（型号/代码/占位符 "XX"）
        return False
    if re.search(r"\d", s):               # 站名一般不含数字
        return False
    return True


def _ticket_interval_ready(od: tuple[str, str] | None) -> bool:
    """Reject editable draft placeholders, leaving real station resolution to the tool."""
    placeholders = {"出发站", "到达站", "起点站", "终点站"}
    return bool(od and all(str(value).strip(" []【】<>〈〉") not in placeholders
                           and str(value).strip() for value in od))


# ---- 从用户原话解析"集合筛选条件"（2026-09-14：把筛选放到工具侧，避免截断冒充缺失）----

_TIME_WINDOWS = (
    # 「饭前/饭后」这类相对钟点放在最前面：它比"中午/晚上"更具体
    (("午饭后", "午饭之后", "中饭后"), "12:00", ""),
    (("晚饭后", "晚饭之后"), "18:00", ""),
    (("午饭前", "午饭之前", "中饭前"), "", "12:00"),
    (("晚饭前", "晚饭之前"), "", "18:00"),
    (("凌晨",), "00:00", "06:00"),
    (("早上", "早晨", "上午", "早班"), "05:00", "12:00"),
    (("中午", "午间"), "11:00", "14:00"),
    (("下午", "午后"), "12:00", "18:00"),
    (("晚上", "晚间", "夜里", "夜间", "晚班", "傍晚"), "17:00", "24:00"),
)

# 值必须与 12306 的座位键名对得上（工具侧按**子串**匹配）：
#   business / first_class / second_class / advanced_soft_sleeper /
#   soft_sleeper / hard_sleeper / soft_seat / hard_seat / no_seat / dongwo
# 顺序敏感：「高级软卧」必须排在「软卧」前面，否则会被子串匹配抢先命中。
_SEAT_KEYWORDS = (
    (("商务座", "商务"), "business"),
    (("一等座",), "first_class"),
    (("二等座",), "second_class"),
    (("高级软卧", "高包"), "advanced_soft_sleeper"),
    (("动卧",), "dongwo"),
    # 泛称"卧铺"不指定软硬：用 "sleeper" 去子串匹配 soft_sleeper/hard_sleeper/动卧
    # 都能命中，正好是用户的意思（别硬猜成软卧或硬卧）
    (("卧铺", "睡觉"), "sleeper"),
    (("软卧",), "soft_sleeper"),
    (("硬卧",), "hard_sleeper"),
    (("软座",), "soft_seat"),
    (("硬座", "坐票"), "hard_seat"),
    # 简称「一等/二等」。必须用否定预查排掉"一等站/二等站"——那是**车站等级**，
    # 语料里就有「武汉站是不是特等站？」这类问法（探针也钉了这条）。
    (("一等座",), "first_class"),
    (("二等座",), "second_class"),
    (("无座", "站票"), "no_seat"),
)

_TYPE_KEYWORDS = (
    # "X字头"是最常见的说法之一，原先整张表都没有它 —— 探针一跑就露出来了
    # 「高速动车」要排在「动车」前面：子串匹配下后者会先把前者吃掉
    # （实测「高速动车」被判成 D，而车迷口语里它指的是 G）
    (("高铁", "高速动车", "G字头", "G 字头"), "G"),
    (("动车", "D字头", "D 字头"), "D"),
    (("城际", "C字头", "C 字头"), "C"),
    (("直达", "Z字头", "Z 字头"), "Z"),
    (("特快", "T字头", "T 字头"), "T"),
    (("快速", "K字头", "K 字头"), "K"),
    (("普速", "普快", "绿皮", "慢车"), "K,T,Z"),
)

# 问"经停/历时/站序"时才允许下发次日参考时刻（D06 红线修复的检索侧开关）
# 问"经停/历时/站序/用时"时才允许下发图定参考时刻（D06 红线修复的检索侧开关）
# 2026-09-17 补：用户实测常问「用时多久/耗时/坐多久」，旧正则只认"要多久/多长时间"，
# 导致这类"已发车次的用时"问题拿不到图定表 → 只能答"数据不可得"。
_STOPS_QUESTION_RE = re.compile(
    r"(经停|停靠|经过哪些站|途经|站序|全程|历时|多长时间|要多久|几个小时"
    r"|用时|耗时|多久|坐多久)"
)


# 粗时段词：口径**刻意不拆细**（早上/上午/傍晚 都按宽口径处理）。
# 但必须把"我们按什么筛的"抛回给用户 —— 实测光看 filters 里的
# "发车时刻≥05:00 / <12:00"，用户根本看不出"上午"被理解成了这么宽。
_COARSE_TIME_WORDS = ("凌晨", "早上", "早晨", "早班", "上午", "中午", "午间",
                      "午后", "下午", "晚上", "晚间", "晚班", "夜里", "夜间", "傍晚")
_EXPLICIT_HOUR_RE = re.compile(r"\d{1,2}\s*[点:：时]")


def _coarse_time_note(*texts: str | None) -> str:
    """粗时段的口径说明：告诉用户按什么筛的、以及怎么收窄。

    用户给了具体钟点时不产生（口径已明确，别加噪声）。
    """
    blob = " ".join(t for t in texts if t)
    if _EXPLICIT_HOUR_RE.search(blob):
        return ""
    for w in _COARSE_TIME_WORDS:
        if w in blob:
            after, before = _parse_time_window(blob)
            if after or before:
                return (f"「{w}」按 {after or '00:00'}–{before or '24:00'} 这一宽口径筛选"
                        f"（早上/上午这类**不细拆**）；若要别的时段，直接给具体钟点"
                        f"（如「9点以后」）就能收窄")
    return ""


def _parse_time_window(*texts: str | None) -> tuple[str, str]:
    """'明天晚上' → ('17:00', '24:00')；'8点以后' → ('08:00', '')；无时段词返回 ('', '')。

    为什么要有"具体钟点"这一支：探针实测「8点以后」「10点前」是极常见的说法，
    而原先只认"早上/下午/晚上"这类**粗时段**，具体钟点一律被静默忽略 ——
    筛选没生效，但模型并不知道（本项目的"静默失败"老问题）。
    粗时段词与钟点同现时按粗时段修正（"下午3点以后" = 15:00）。
    """
    blob = " ".join(t for t in texts if t)

    m = re.search(r"(\d{1,2})\s*[点:：时]\s*(以后|之后|起|以前|之前|后|前)", blob)
    if m:
        hour = int(m.group(1))
        if hour <= 12 and any(w in blob for w in ("下午", "午后", "晚上", "晚间",
                                                  "夜里", "夜间", "傍晚")):
            if hour < 12:
                hour += 12                      # 下午3点 → 15 点
        elif hour == 12 and any(w in blob for w in ("上午", "早上", "早晨", "凌晨")):
            hour = 0                            # 上午12点 → 0 点
        if 0 <= hour <= 23:
            hh = f"{hour:02d}:00"
            if m.group(2) in ("以后", "之后", "后", "起"):
                return hh, ""
            return "", hh

    for words, after, before in _TIME_WINDOWS:
        if any(w in blob for w in words):
            return after, before
    return "", ""


# 席别简称：不能用子串匹配（"一等" 会命中"一等站"这种**车站等级**说法）
_SEAT_ABBR_RE = (
    (re.compile(r"一等(?!站)"), "first_class"),
    (re.compile(r"二等(?!站)"), "second_class"),
)


def _parse_seat(*texts: str | None) -> str:
    blob = " ".join(t for t in texts if t)
    for words, seat in _SEAT_KEYWORDS:
        if any(w in blob for w in words):
            return seat
    for pat, seat in _SEAT_ABBR_RE:
        if pat.search(blob):
            return seat
    return ""


def _parse_train_type(*texts: str | None) -> str:
    blob = " ".join(t for t in texts if t)
    for words, ttype in _TYPE_KEYWORDS:
        if any(w in blob for w in words):
            from app.fuck_cr import Mode, selected_mode
            if selected_mode() is Mode.PHASE1:
                return {"K": "K,V", "T": "T,N", "K,T,Z": "K,T,Z,N,V,Y"}.get(ttype, ttype)
            return ttype
    return ""


def _train_code_from_message(message: str) -> str | None:
    """从原话里兜底解析车次号（含"1461"这种无"次"字的裸数字写法）。

    仅用于**槽位为空**时补位：`extract_train_code` 要求数字后接"次"，
    而用户常写"1461 都经过哪些站"（实测 D05）。
    """
    code = extract_train_code(message)
    if code:
        return code
    m = re.match(r"^\s*(\d{1,4})(?![A-Za-z0-9_-])", message or "")
    if m:
        num = m.group(1)
        if not re.match(r"^(?:19|20)\d{2}$", num):     # 年份形态不算车次
            return num
    return None


# 时效敏感问题（开通/停运/调图/公告/最新进展）：需要"最新一批 + 全量一批"两份证据
_FRESHNESS_RE = re.compile(r"(开通|停运|停办|调图|公告|最新|进展|现在|目前|是否已经|通车|试运行|什么时候开)")


def _is_freshness_question(message: str | None, target: str | None) -> bool:
    return bool(_FRESHNESS_RE.search(f"{message or ''} {target or ''}"))


# ---- 线路名识别（F06/F05：按线路名查站序、指定径路里程）----
_LINE_TOKEN_RE = re.compile(r"([\u4e00-\u9fa5]{2,10}?(?:高速线|高铁|客专|铁路|通道|线))")
# 泛指词不算线路名（"走哪条线路""沿线" 等）
_LINE_STOPWORDS = {
    "线路", "哪条线", "这条线", "那条线", "本条线", "沿线", "干线", "支线", "专线",
    "单线", "双线", "复线", "哪条线路", "铁路线", "这条线路", "什么线",
}
# 问句里出现这些词，说明用户问的是"这条线本身"（站序/里程），而不是两站间怎么走
_LINE_ASK_RE = re.compile(r"(经过哪些站|经过的站|站序|沿线|经过哪里|多少个站|几站|多少公里|里程|全程|全长)")

# 里程/车站档案类问法（2026-09-15 新增本地字典 rail.mileage）：
# 这类问题此前**完全空白**（只能靠模型瞎猜）。里程与车站档案都是"字典类"数据，
# 已本地化为毫秒级查询，故可放心按关键词直接路由，不必担心拖慢响应。
_MILEAGE_RE = re.compile(r"(多少公里|多少千米|几公里|多少里程|里程|距离|多远)")
# 严格版"问站序"：用于区分「纯里程」与「站序+里程」。不能复用 _LINE_ASK_RE —— 
# 后者含"多少公里/里程"，会把"北京南到济南西多少公里"误判成站序问题，
# 于是又去调慢接口（rail.line_stations 冷启动实测 ~19s）。
_STOPS_SEQ_RE = re.compile(r"(经过哪些站|经过的站|站序|沿线|经过哪里|多少个站|几站|有哪些站)")

_STATION_PROFILE_RE = re.compile(r"(车站编号|TMIS|编组数|接算站|营业限制|订票区号|电报码|编号)")


# 先剥掉动词/疑问/泛称，避免把"北京到上海走哪条线"整段当成线路名
_LINE_NOISE_RE = re.compile(
    r"(请问|帮我|查一下|一下|走|坐|乘|从|到|去|的|沿线|经过|途经|哪条|这条|那条|"
    r"多少公里|多少千米|里程|全程|全长|站序|几站|多少个站|呢|吗|？|\?)"
)


def _detect_line_name(text: str | None) -> str | None:
    """从原话/槽位里识别线路名（如 京沪线 / 老京沪线 / 京沪高速线）。

    先剥离动词与疑问词再匹配（否则"北京到上海走哪条线"会被整段吞掉），
    再过滤泛指词（线路/干线/支线…）；找不到返回 None。
    """
    cleaned = _LINE_NOISE_RE.sub(" ", text or "")
    for m in _LINE_TOKEN_RE.finditer(cleaned):
        token = m.group(1).strip()
        if token in _LINE_STOPWORDS or len(token) < 3:
            continue
        return token
    return None


def _asks_about_line(text: str | None) -> bool:
    return bool(_LINE_ASK_RE.search(text or ""))


_STATION_IN_TEXT_RE = re.compile(r"([\u4e00-\u9fa5]{2,6}?)站")
# 不能当站名的前缀（"换乘车站/始发车站/终点车站" 这类会把"换乘车"当站名）
_STATION_TEXT_STOPWORDS = ("车站", "乘车站", "发车站", "到车站", "终点站", "始发站", "这", "那", "该", "本")


async def _station_from_text(message: str | None) -> str:
    """从原话里取站名（槽位抽取失败时的兜底）。

    两级策略：
    1. **优先用本地站点库做最长匹配**（`rt.all_stations()`，3384 站，最可靠）——
       在整句里找出现的最长站名（避免把"北京南站的车"切出"北京南站的车"）；
    2. 本地库不可用时退回保守正则 + 停用词过滤。
    """
    text = message or ""
    if not text:
        return ""
    db_ok = False
    try:
        await rt.ensure_loaded()          # 加载包内站点静态表（不联网，实测 ~0ms）
        names = [n for n in rt.all_stations().keys() if 2 <= len(n) <= 8]
        db_ok = bool(names)
        hits = [n for n in names if n in text]
        if hits:
            return max(hits, key=len)          # 最长匹配：北京南 优先于 北京
    except Exception as e:  # noqa: BLE001 —— 本地站点库不可用不应影响路由
        # ⚠️ 这里**必须留痕**：曾经因为少了一句 import 导致 NameError 被静默吞掉，
        # 于是"权威站点库匹配"从未生效、悄悄退回正则（把"换乘车站"切成"换乘车"）。
        _log.warning("本地站点库匹配不可用，退回正则兜底：%s: %s", type(e).__name__, e)
    if db_ok:
        # 本地库可用却无任何站名命中 → 原话里确实没有真实站名
        # （如"换乘车站的编号怎么看"），**不得**用正则硬切出"换乘车"这种假站名
        return ""
    for m in _STATION_IN_TEXT_RE.finditer(text):
        cand = m.group(1).strip()
        if any(cand.endswith(w) or cand == w for w in _STATION_TEXT_STOPWORDS):
            continue
        if _station_like(cand):
            return cand
    return ""


def _wants_stops(message: str | None) -> bool:
    return bool(_STOPS_QUESTION_RE.search(message or "") or (
        os.environ.get("APP_VARIANT", "main").lower() != "lm"
        and re.search(r"时刻表|图定时刻", message or "")))


_SCREEN_DEPART_RE = re.compile(r"(出发|始发|发车|送站|开车)")
_SCREEN_ARRIVE_RE = re.compile(r"(到达|到站|接站|终到)")


def _screen_direction(message: str | None) -> str | None:
    """从原话判断大屏方向：'出发屏' → departure，'到达屏' → arrival，未指定 → None（两侧都要）。"""
    text = message or ""
    dep = bool(_SCREEN_DEPART_RE.search(text))
    arr = bool(_SCREEN_ARRIVE_RE.search(text))
    if dep and not arr:
        return "departure"
    if arr and not dep:
        return "arrival"
    return None


@request_scope
async def retrieve(
    intent: str,
    slots: Slots,
    question_type: str | None = None,
    message: str | None = None,
    prefetch=None,          # Prefetch | None：投机预取（perf P0-3），命中即复用
    display_action: dict | None = None,
) -> dict:
    """按意图与槽位检索数据，返回 {data, sources, tool_trace, note}。

    question_type 影响检索策略：
      knowledge → 不走实时数据源（避免用错工具），改为 web 搜索取据供模型参考
      mixed     → 实时计划照常执行，额外补一次 web 搜索供知识部分使用
    """
    data: list[dict] = []
    sources: list[str] = []
    trace: list[str] = []
    notes: list[str] = []
    display_errors: list[dict[str, str]] = []

    loc = slots.location
    tgt_raw = slots.target
    time_ = slots.time
    direction = slots.direction

    # 车次号归一化："G1次列车" -> "G1"（LLM 常带后缀，直接匹配会失败）
    train_code = extract_train_code(tgt_raw)
    tgt = train_code or tgt_raw

    # 起讫站：只认显式区间表述（"北京到上海"）；
    # location+target 仅在**两侧都像站名**时才兜底，避免伪造区间（见 _station_like）
    od = parse_od(direction) or parse_od(loc) or parse_od(tgt)
    if not od and loc and tgt and loc != tgt and _station_like(loc) and _station_like(tgt):
        od = (loc, tgt)

    # ---- 原话兜底（R1 缺陷 P0-3：F01/D05 槽位抽取为空导致该调的工具没调）----
    # 抽取层偶尔返回空槽位（实测 rail_line/schedule 各一例），而**答案就在用户原话里**。
    # 这里直接用原话补：区间表述 → od；车次号 → tgt。宁可多解析一次，也不能空手去搜网页。
    if not od and message:
        od = parse_od(message)
    if not tgt and message:
        tgt = _train_code_from_message(message)
        if tgt:
            tgt_raw = tgt

    requested_trains = list(dict.fromkeys(
        m.group(0).upper() for m in _MULTI_TRAIN_RE.finditer(message or "")
        if rt.is_train_code(m.group(0))
    ))
    if not requested_trains and tgt:
        requested_trains = [tgt]

    if os.environ.get("APP_VARIANT", "main").lower() != "lm":
        frame = slots.raw.get("service_query") if isinstance(slots.raw, dict) else None
        trains = service_dispatch.train_codes(message or "")
        if not display_action and len(trains) > service_dispatch.MAX_TRAINS:
            return {"data": [], "display_errors": [], "sources": [], "tool_trace": [],
                    "note": service_dispatch.overflow(len(trains)), "direct_answer": service_dispatch.overflow(len(trains))}
        if isinstance(frame, dict):
            if frame.get("clarification"):
                return {"data": [], "display_errors": [], "sources": [], "tool_trace": [],
                        "note": frame["clarification"], "direct_answer": frame["clarification"]}
            from app.pipeline import service_batch
            return await service_batch.execute(frame.get("trains") or [], frame.get("operations") or [],
                                               date=time_, dates=frame.get("dates"), od=od, message=message or "",
                                               recent=not time_ and bool(re.search(r"最近|历史记录", message or "")))
        # Contextual planning can still produce a scalar intent. Expand its
        # explicit train collection into independent jobs after slot resolution.
        from app.pipeline.service_dates import select_dates
        date_selection = select_dates(message or "")
        if (len(trains) > 1 or len(date_selection.days) > 1 or date_selection.error) and question_type in {"realtime", "mixed"} and not display_action:
            operation = {"schedule": "schedule", "emu_routing": "routing", "ticket": "fare" if _FARE_RE.search(message or "") else "ticket"}.get(intent)
            if operation:
                contextual = service_dispatch.decide(message or "")
                contextual_frame = contextual[2].raw.get("service_query") if contextual else None
                if not isinstance(contextual_frame, dict) or contextual_frame.get("clarification"):
                    reply = (contextual_frame.get("clarification") if contextual_frame else None) or "请确认这些车次共同查询的服务、日期和乘车区间，或按明确的日期及区间分开查询；本次未发起数据查询。"
                    return {"data": [], "display_errors": [], "sources": [], "tool_trace": [], "note": reply, "direct_answer": reply}
                from app.pipeline import service_batch
                return await service_batch.execute(trains, contextual_frame["operations"], date=time_, dates=contextual_frame.get("dates"), od=od, message=message or "",
                                                   recent=not time_ and bool(re.search(r"最近|历史记录", message or "")))

    # ---- 按意图计划调用的工具与参数 ----

    # 计划层面的说明（如"为何没发起某个查询"）：会并入最终 note，
    # 让生成层如实说明"缺少什么"，而不是把"没查"说成"查询失败"（修复 C06/C08/L03/D09）
    plan_notes: list[str] = []
    main_ticket = (os.environ.get("APP_VARIANT", "main").lower() != "lm"
                   and intent == "ticket" and not _FARE_RE.search(message or ""))
    direct_ticket = main_ticket and (question_type or "realtime") == "realtime" and not display_action
    direct_fare = (os.environ.get("APP_VARIANT", "main").lower() != "lm"
                   and intent == "ticket" and bool(_FARE_RE.search(message or ""))
                   and question_type == "realtime" and not display_action)
    ticket_reply = ""
    # 粗时段口径一次性挂在这里（声明之后、意图分派之前）：凡是按时段筛选的意图都会带上，
    # 避免在 ticket/schedule/screen 三处各插一遍（重复且容易漏）。
    _ct_note = _coarse_time_note(message, time_, slots.extra)
    if _ct_note:
        plan_notes.append(_ct_note)

    if os.environ.get("APP_VARIANT", "main").lower() != "lm" and intent == "ticket" and _FARE_RE.search(message or "") and select_fare_basis(message) is None:
        return {"data": [], "display_errors": [], "sources": [], "tool_trace": [], "note": FARE_CLARIFICATION, "direct_answer": FARE_CLARIFICATION}

    def _plan(intent: str) -> list[tuple[str, dict]]:
        nonlocal ticket_reply
        if intent == "ticket":
            # 票价与余票分开查询：票价接口只给价格，不承诺席位可售。
            plan: list[tuple[str, dict]] = []
            fare_query = bool(_FARE_RE.search(message or ""))
            if fare_query:
                if direct_fare and len(requested_trains) > 1:
                    ticket_reply = "请一次指定一个车次及实际乘车区间查询票价。"
                    return []
                if od and (not direct_fare or _ticket_interval_ready(od)):
                    plan.append(("ticket.price", {
                        "from_station": od[0], "to_station": od[1],
                        "date": (normalize_date(time_) if os.environ.get("APP_VARIANT", "main").lower() != "lm" else time_ or None),
                        "train": requested_trains[0] if requested_trains else None,
                        **({"fare_basis": select_fare_basis(message or "")}
                           if os.environ.get("APP_VARIANT", "main").lower() != "lm" else {}),
                    }))
                else:
                    plan_notes.append("未发起票价查询：需要出发站和到达站（例如「北京南到上海虹桥」）")
                    if direct_fare:
                        ticket_reply = "查询票价还缺少完整区间，请补充实际出发站和到达站。"
                return plan
            if main_ticket:
                # A service's terminal stations are not the user's boarding interval.
                # Never treat train.schedule seats or a timetable card as completion.
                if not _ticket_interval_ready(od):
                    note = "未发起余票查询：缺少完整区间（未识别出发站与到达站），请补充实际乘车区间"
                    plan_notes.append(note)
                    ticket_reply = ticket_answer.missing_interval(tgt, time_) if direct_ticket else ""
                    return []
                after, before = _parse_time_window(message, direction, time_, slots.extra)
                codes = [code for code in requested_trains if _is_train_code(code)]
                if len(codes) > 1:
                    note = "暂未发起余票查询：本次列出多个车次，请一次指定一个车次及实际乘车区间"
                    plan_notes.append(note)
                    ticket_reply = note if direct_ticket else ""
                    return []
                return [("ticket.query", {
                    "from_station": od[0], "to_station": od[1], "date": time_ or None,
                    "train": codes[0] if codes else None, "after_time": after or None, "before_time": before or None,
                    "seat": _parse_seat(message, slots.extra) or None,
                    "train_type": _parse_train_type(message, slots.extra) or None,
                })]
            if _is_train_code(tgt):
                # 目标是"某车次的余票/席别"（如"G1 明天还有商务座吗"）：
                # ticket.query 需要起讫站，这里改走 train.schedule 直接取该车次席别
                # （2026-09-14 修复 C04/C09：此前后者退化成 station.lookup("G1") → 必然失败）
                plan.append(("train.schedule", {
                    "train": tgt, "date": time_ or None,
                    "include_reference": _wants_stops(message) or None,
                }))
                if od:
                    plan.append(("ticket.query", {
                        "from_station": od[0], "to_station": od[1],
                        "date": time_ or None,
                    }))
                else:
                    plan_notes.append(
                        f"查询的是车次 {tgt} 的席别：已用 train.schedule 取该车次余票；"
                        "区间余票需要出发站与到达站"
                    )
                return plan
            if od:
                after, before = _parse_time_window(message, direction, time_, slots.extra)
                plan.append(("ticket.query", {
                    "from_station": od[0], "to_station": od[1],
                    "date": time_ or None,
                    # 把"晚上/上午/二等座/普速"这类条件交给工具过滤，
                    # 而不是让模型在前 N 条里找（截断冒充缺失的根因）
                    "after_time": after or None,
                    "before_time": before or None,
                    "seat": _parse_seat(message, slots.extra) or None,
                    "train_type": _parse_train_type(message, slots.extra) or None,
                }))
                # 补充站点代码信息，便于生成层解释
                plan.append(("station.lookup", {"name": od[0]}))
            elif loc or tgt:
                plan.append(("station.lookup", {"name": loc or tgt or ""}))
                plan_notes.append(
                    "未发起余票查询：缺少完整区间（需要出发站与到达站，如「北京到上海」）；"
                    f"本次只做了站点核对（{loc or tgt}）"
                )
            else:
                # 实时意图缺参**不得**退化成通用网页搜索（会命中无关百科，实测 F01/D09）
                plan_notes.append(
                    "未发起余票查询：未识别出发站与到达站，请用户补充区间（如「北京到上海」）后重查"
                )
            return plan
        if intent == "rail_line":
            # 线路/径路/里程查询：两站间最短径路（rail.line）或按线路名的指定径路（rail.line_stations）
            plan = []
            line_name = _detect_line_name(" ".join(filter(None, [tgt, slots.extra, message])))
            # ---- 纯"里程"问题 → 只用本地字典（毫秒级），不再拖上慢接口 ----
            # 为什么单独分流：rail.line_stations（指定径路）冷启动实测 ~19s（要抓 3 个 800KB 页面），
            # 而"多少公里"这类问题本地 GTFS 快照即可回答（实测与黄河里程表互证：406km / 1318km）。
            # 只有同时问"经过哪些站/站序"时，才继续走 rail.line*（那是站序的权威口径）。
            mileage_ask = bool(_MILEAGE_RE.search(message or "") or _MILEAGE_RE.search(slots.extra or ""))
            stops_ask = bool(_STOPS_SEQ_RE.search(message or "") or _STOPS_SEQ_RE.search(slots.extra or ""))
            if mileage_ask:
                if line_name:
                    plan.append(("rail.mileage", {"line": line_name}))
                elif od:
                    plan.append(("rail.mileage", {"from": od[0], "to": od[1]}))
                    plan.append(("station.lookup", {"name": od[0]}))
                elif loc:
                    plan.append(("rail.mileage", {"station": loc}))
                if plan and not stops_ask:
                    # 纯里程问题：本地字典已够，直接返回，不去碰冷启动 ~19s 的指定径路接口
                    plan_notes.append(
                        "里程取自**本地数据字典**（GTFS 周更快照 / 黄河铁路网客运里程表），"
                        "口径是两站间的**图定径路里程**，不是最短径路、也不是票价里程"
                    )
                    return plan
                if plan:
                    plan_notes.append(
                        "里程取自**本地数据字典**（GTFS 周更快照 / 黄河铁路网客运里程表）；"
                        "站序取自黄河铁路网指定径路，两者口径可能不同"
                    )
            # 按线路名问站序/里程（F06/F05）：走"指定径路"接口，可给出既有线口径
            if line_name and (_asks_about_line(message) or _asks_about_line(slots.extra) or not od):
                plan.append(("rail.line_stations", {
                    "line": line_name,
                    "from_station": od[0] if od else None,
                    "to_station": od[1] if od else None,
                }))
                if od:
                    plan_notes.append(
                        f"按线路名「{line_name}」查的是**指定径路**（该线路口径，如既有线/普速里程），"
                        "与两站间最短径路（可能走高线）口径不同"
                    )
            elif od:
                plan.append(("rail.line", {
                    "from_station": od[0], "to_station": od[1],
                }))
                plan.append(("station.lookup", {"name": od[0]}))
            elif tgt:
                # 只给了线路名但没识别出可查线路 → 搜索兜底（明确说明能力边界）
                plan.append(("web.search", {"q": f"{tgt} 经过哪些车站 线路"}))
                plan_notes.append(
                    f"未在径路库中识别出线路「{tgt}」的站序能力，已改用检索；"
                    "如需按线路名查站序，请给出规范线路名（如 京沪线 / 陇海线）"
                )
            else:
                # 同上：径路属实时/事实型，缺区间时明确追问，而不是拿整句去搜索
                plan_notes.append(
                    "未发起径路查询：未识别出发站与到达站（径路需要两个车站），"
                    "请用户补充区间（如「北京到上海」）后重查"
                )
            return plan
        if intent == "emu_routing":
            # 车组交路/担当车组查询：核心是 emu.routing
            plan = []
            recent = (os.environ.get("APP_VARIANT", "main").lower() != "lm"
                      and not time_ and bool(re.search(r"最近|历史记录", message or "")))
            if _is_train_code(tgt):
                if is_emu_train_code(tgt):
                    plan.append(("emu.routing", {"train": tgt, "date": time_ or None, **({"recent": True} if recent else {})}))
                    plan.append(("train.schedule", {
                        "train": tgt, "date": time_ or None,
                        "include_reference": _wants_stops(message) or None,
                    }))
                else:
                    plan_notes.append(
                        f"{tgt} 为普速/非动车组车次，当前交路数据源 rail.re 不支持其交路及担当查询。"
                        "不能提供该车次的机车或车组担当信息；时刻表可另行查询。"
                    )
            elif tgt and _EMU_LIKE_RE.match(str(tgt).strip()):
                plan.append(("emu.routing", {"emu_no": tgt, "date": time_ or None, **({"recent": True} if recent else {})}))
            else:
                # 目标既不是车次号也不是车组号（如"京沪标杆"）：
                # 不要再把它塞进交路查询（必然格式失败），改走检索并说明需要具体车次
                plan.append(("web.search", {"q": (message or f"{loc or ''} {tgt or ''}").strip()}))
                plan_notes.append(
                    f"“{tgt or '（未给出对象）'}”不是车次号/车组号，无法直接查担当车组；"
                    "已改用检索，请提供具体车次（如 G1）或车组号（如 CR400BFA-5159）"
                )
            return plan
        if intent == "schedule":
            plan = []
            # 多个车次分别向 12306 查询；一个号码无结果时，不用另一个车次反推。
            if len(requested_trains) > 1:
                for code in requested_trains:
                    plan.append(("train.schedule", {
                        "train": code, "date": time_ or None,
                        "include_reference": _wants_stops(message) or None,
                    }))
                plan_notes.append("多个车次已分别查询；某车次无独立查询结果时，不从其他车次的方向或时刻推算。")
                return plan
            if _is_train_code(tgt):
                # 车次明确：实时时刻 + 担当车组
                # include_reference 只在用户问"经停/历时/站序"时为真（D06 红线修复）
                plan.append(("train.schedule", {
                    "train": tgt, "date": time_ or None,
                    "include_reference": _wants_stops(message) or None,
                }))
                if is_emu_train_code(tgt):
                    plan.append(("emu.routing", {"train": tgt, "date": time_ or None}))
            elif tgt:
                # 车型（如 CR400AF）：查其担当交路
                plan.append(("emu.routing", {"emu_no": tgt, "date": time_ or None}))
                if _EMU_LIKE_RE.match(str(tgt).strip()):
                    plan_notes.append(
                        "车组交路记录中的日期和时间是交路记录时刻，不是列车到发时刻；"
                        "请提供具体车次号（如 G8931）才能查询列车时刻表。"
                    )
            if loc:
                plan.append(("station.lookup", {"name": loc}))
            # 区间时刻查询（如"北京到上海有哪些车"）→ 实时余票/车次列表
            if od:
                after, before = _parse_time_window(message, direction, time_, slots.extra)
                plan.append(("ticket.query", {
                    "from_station": od[0], "to_station": od[1],
                    "date": time_ or None,
                    "after_time": after or None,
                    "before_time": before or None,
                    "seat": _parse_seat(message, slots.extra) or None,
                    "train_type": _parse_train_type(message, slots.extra) or None,
                }))
            if not plan:
                # 既没有车次也没有完整区间（如"明天下午到上海的高铁几点"）：
                # 明确说明缺什么，不要拿整句去搜索（会命中无关百科）
                plan_notes.append(
                    "未发起查询：缺少出发站（区间时刻需要「出发站→到达站」）或具体车次；"
                    "请补充出发地后重试"
                )
            return plan
        if intent == "photo_spot":
            plan = []
            if loc or tgt:
                plan.append(("station.lookup", {"name": loc or tgt or ""}))
            plan.append(("cnrail.map", {"location": loc or tgt}))
            if tgt:
                # 车次 → 查担当车组；车型 → 查该车型交路
                plan.append(("emu.routing", {
                    "train" if _is_train_code(tgt) else "emu_no": tgt,
                    "date": time_ or None,
                }))
            # 机位线索改走**本地库**（photo.spot，零延迟、不联网）。
            # 为什么不再用 `f"{loc} {tgt} 铁路拍摄 机位"` 打 web.search（2026-10-06 实测）：
            #   裸地点名会让引擎整体退回"旅游/百科"语境 —— 查「吉林市 铁路拍摄 机位」返回
            #   吉林市百度百科；查「北京南站 CR400AF 拍摄 机位」返回北京旅游攻略。
            #   更糟的是工具仍返回 ok=True、"相关 5 条"，把无关内容冒充成机位答案。
            # 机位有效内容只在"两个具体铁路实体"（如 成昆铁路+关村坝）语境下才被检索到，
            # 且引擎反爬使实时检索无法稳定；故离线建库 + 线上查表。
            place = loc or tgt or (od[0] if od else "")
            if place:
                plan.append(("photo.spot", {
                    "station": place,
                    "line": _detect_line_name(" ".join(filter(None, [tgt, slots.extra, message]))) or None,
                }))
            return plan
        if intent == "station":
            plan = []
            target_station = loc or tgt or (od[0] if od else "")
            if target_station:
                plan.append(("station.lookup", {"name": target_station}))
            # 注：不再调用 railre —— rail.re 主站是前端渲染 SPA，`/{站名}` 实测恒 404，
            # 调用它只会稳定失败并往 note 里塞一条误导性说明（见 审计报告（历史） P1-3）。
            # 车站信息由 station.lookup（12306 站点库）与 cnrail.map（地图外链）覆盖。
            if target_station:
                plan.append(("cnrail.map", {"location": target_station}))
            return plan
        # news / general：用 web.search 检索
        query = f"{loc or ''} {direction or ''} {tgt or ''} 铁路".strip() or "中国铁路 最新资讯"
        if intent == "news" or _is_freshness_question(message, tgt):
            # 资讯类"搜两遍"（R1 P1-7 / H01-H02）：一遍按最新（时效过滤）、一遍不滤，
            # 两批结果都进事实块，由 prompt 的"时效优先"规则择优；带日期的那批优先采信。
            q = (message or query).strip()
            return [
                ("web.search", {"q": q, "freshness": "month", "limit": 5}),
                ("web.search", {"q": q, "limit": 5}),
            ]
        return [
            ("web.search", {"q": query}),
        ]

    plan = _plan(intent)
    if isinstance(display_action, dict) and display_action.get("kind") == "train_schedule_batch":
        trains = list(dict.fromkeys(str(code).strip().upper() for code in display_action.get("trains", [])
                                    if rt.is_train_code(str(code))))
        date_value = display_action.get("date")
        plan = [("train.schedule", {"train": code, "date": date_value, "include_reference": True})
                for code in trains]
        if not trains:
            plan_notes.append("未发起批量时刻查询：缺少有效车次")

    # 知识型问题：实时数据源不适用（如"样车车组号"查 emu.routing 必然落空），
    # 改为 web 搜索取据，让模型在"有据可依"的前提下结合自身知识作答。
    if question_type == "knowledge":
        q = (message or f"{loc or ''} {tgt or ''} 中国铁路").strip()
        station_steps = [step for step in plan if step[0] in ("station.lookup", "cnrail.map")]
        force_station = intent == "station" or bool(_STATION_FACT_RE.search(message or ""))
        if station_steps and force_station:
            # 站名/电报码"看似常识、实为精确查表"：保留站点库，网页搜索只作补充
            # （2026-09-14 修复 E01★/E06：原实现整替换成 web.search → 给不出 AOH）
            plan = station_steps + [("web.search", {"q": q, "limit": 5})]
            plan_notes.append(
                "该问题涉及站点事实（站名/电报码/站台）：已保留站点库精确查询，网页搜索仅作补充"
            )
        else:
            plan = [("web.search", {"q": q, "limit": 5})]
    elif question_type == "mixed":
        q = (message or f"{loc or ''} {tgt or ''} 中国铁路").strip()
        plan = plan + [("web.search", {"q": q, "limit": 5})]

    # 结构化 UI 动作优先于模型意图路由，车次列表始终由参数提供。
    if isinstance(display_action, dict) and display_action.get("kind") == "train_schedule_batch":
        action_trains = list(dict.fromkeys(str(code).strip().upper() for code in display_action.get("trains", [])
                                           if rt.is_train_code(str(code))))
        plan = [("train.schedule", {"train": code, "date": display_action.get("date"), "include_reference": True})
                for code in action_trains]
    elif isinstance(display_action, dict) and display_action.get("kind") == "emu_routing":
        query_value = str(display_action.get("query") or "").strip()
        if query_value:
            param_key = "train" if _is_train_code(query_value) else "emu_no"
            plan = [("emu.routing", {param_key: query_value, "date": display_action.get("date"), "recent": display_action.get("recent") is True})]

    # ---- 车站档案（rail.mileage）：问"编号/接算站/营业限制/电报码"时补一次本地字典查询 ----
    # 本地缓存命中即毫秒级；未命中才联网抓一次并回填（见 app/data/dict.py）。
    if question_type != "knowledge" and _STATION_PROFILE_RE.search(message or ""):
        profile_station = loc or (od[0] if od else "") or tgt or await _station_from_text(message)
        if profile_station and _station_like(profile_station) and not any(
            step[0] == "rail.mileage" for step in plan
        ):
            plan.append(("rail.mileage", {"station": profile_station}))
            plan_notes.append(
                f"该问法涉及车站档案（编号/接算站/营业限制等）：已查本地字典「{profile_station}」"
            )

    # ---- 车站大屏（station.screen）：命中"大屏/检票口/正晚点"类关键词时补一次车站级查询 ----
    # 只在**这类问法出现时**才调，避免每个车站问题都多打一次 12306（限流敏感）。
    # 知识型问题不调（"大屏怎么用"这类不该打实时接口）。
    _screen_strong = bool(_SCREEN_STRONG_RE.search(message or ""))
    if question_type != "knowledge" and (
        _screen_strong or _SCREEN_WEAK_RE.search(message or "")
    ):
        screen_station = loc or tgt or (od[0] if od else "")
        if screen_station and _station_like(screen_station):
            if not any(step[0] == "station.screen" for step in plan):
                # 时段/车种过滤必须一起下发：本接口一次返回全天 200–700 条，
                # 若只截断前 N 条，"下午有哪些高铁"会拿到凌晨的车（截断冒充缺失的老毛病）。
                after, before = _parse_time_window(message, direction, time_, slots.extra)
                ttype = _parse_train_type(message, slots.extra)
                plan = plan + [("station.screen", {
                    "station": screen_station,
                    "date": time_ or None,
                    "direction": _screen_direction(message),
                    "after_time": after or None,
                    "before_time": before or None,
                    "train_type": ttype or None,
                })]
                applied = "、".join(filter(None, [
                    f"时段{after}-{before}" if after or before else "",
                    f"车种{ttype}" if ttype else "",
                ]))
                plan_notes.append(
                    f"该问法涉及车站到发大屏：已按车站「{screen_station}」查询当日全部到发车次"
                    "（含站台、车底型号、担当客运段）"
                    + (f"，并按 {applied} 过滤" if applied else "")
                )
        elif _screen_strong:
            # 只有"大屏"这类强信号才值得提醒缺站名；"G1 今天晚点了吗"不该被塞这条噪声说明
            plan_notes.append(
                "未发起车站大屏查询：未识别出具体车站；"
                "请补充站名（如「北京南站大屏」）后重查"
            )

    # 交路是已发生的担当记录，未来日期不能用历史记录推断或报查询失败。
    # 放在所有意图及结构化动作计划生成之后，确保没有旁路调用。
    current_plan = []
    for name, params in plan:
        train = params.get("train")
        if name == "emu.routing" and train and not is_emu_train_code(str(train)):
            if intent == "emu_routing" or (isinstance(display_action, dict) and display_action.get("kind") == "emu_routing"):
                plan_notes.append(f"{train} 为普速/非动车组车次，当前交路数据源 rail.re 不支持其交路及担当查询。")
            continue
        future_day = (future_railway_date(params.get("date") or time_ or message)
                      if name == "emu.routing" else "")
        if future_day:
            plan_notes.append(
                f"{future_day} 是未来日期，列车尚未发车，担当车组和交路无法提前确定；"
                "未查询交路，这不属于查询失败。可查询该日期的列车时刻及余票。"
            )
        else:
            current_plan.append((name, params))
    plan = current_plan
    if os.environ.get("APP_VARIANT", "main").lower() != "lm":
        from app.pipeline.ticket_pair import expand
        plan = expand(plan, message or "")

    # ---- 工具并发执行（M11.1 成本/延迟治理）----
    # 计划内的工具彼此**无依赖**（各自独立取数），早期串行执行导致
    # 一次 photo_spot 查询最坏要等 4 个外部站点依次超时（实测 ~48s）。
    # 现在并发执行并保持**计划顺序**输出，失败依然不影响整体。
    sem = asyncio.Semaphore(max(1, int(get_settings().tool_concurrency)))

    async def _run_one(name: str, params: dict) -> ToolResult:
        async with sem:
            started = time.perf_counter()
            try:
                # 投机预取命中（同名同参）→ 直接复用，省下一次外部往返
                hit = prefetch.take(name, params) if prefetch is not None else None
                if hit is not None:
                    result = await hit
                    if isinstance(result, ToolResult):
                        from app.metrics import record_tool
                        record_tool(name, result.ok, (time.perf_counter() - started) * 1000)
                        return result
                result = await registry.invoke_by_name(name, params)
                from app.metrics import record_tool
                record_tool(name, result.ok, (time.perf_counter() - started) * 1000)
                return result
            except Exception as e:  # noqa: BLE001 —— 单个工具异常不得拖垮整体检索
                from app.metrics import record_tool
                record_tool(name, False, (time.perf_counter() - started) * 1000)
                _log.warning("工具 %s 调用异常: %s: %s", name, type(e).__name__, e)
                return ToolResult(
                    ok=False,
                    error=f"工具执行异常（{type(e).__name__}）",
                    note="该工具执行时出现异常，已跳过",
                )

    tasks = [asyncio.create_task(_run_one(n, p)) for n, p in plan]
    try:
        results = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    if os.environ.get("APP_VARIANT", "main").lower() != "lm":
        from app.pipeline.ticket_pair import complete_collection
        await complete_collection(plan, results, _run_one, message or "")
        for index, ((name, params), result) in enumerate(zip(plan, results)):
            payload = result.data if isinstance(result, ToolResult) and isinstance(result.data, dict) else {}
            if (name == "train.schedule" and result.ok and not payload.get("stops")
                    and (payload.get("source") == "offline-cache" or payload.get("matches"))):
                results[index] = ToolResult(
                    ok=False,
                    error=f"未取得 {params.get('train')} 的时刻表：{payload.get('realtime_error') or '仅有基础车次目录或相似车次，不含所请求车次的时刻'}",
                    note=result.note, sources=result.sources,
                )

    # 用户问具体车组的“今天时刻表”时，先由 rail.re 找当日担当车次，再逐车查 12306。
    # rail.re 的时间字段只作交路记录时间使用，绝不作为列车到发时刻。
    if intent == "schedule":
        emu_result = next((
            result for (name, params), result in zip(plan, results)
            if name == "emu.routing" and params.get("emu_no")
            and isinstance(result, ToolResult) and result.ok
        ), None)
        emu_data = emu_result.data if emu_result and isinstance(emu_result.data, dict) else {}
        if emu_data.get("kind") == "emu" and emu_data.get("match_mode") == "exact":
            focus_date = emu_data.get("focus_date")
            records = emu_data.get("today_records") or []
            unit_trains = list(dict.fromkeys(
                str(row.get("train_code") or "").strip().upper()
                for row in records
                if row.get("date") == focus_date and row.get("train_code")
            ))
            if unit_trains:
                unit_plan = [("train.schedule", {
                    "train": code, "date": focus_date,
                    "include_reference": _wants_stops(message) or None,
                }) for code in unit_trains]
                unit_results = await asyncio.gather(*(
                    _run_one(name, params) for name, params in unit_plan
                ))
                plan.extend(unit_plan)
                results.extend(unit_results)
                plan_notes.append(
                    f"已按 {focus_date} 的车组交路记录找到担当车次，并分别查询这些车次的 12306 时刻；"
                    "交路记录时间不作为列车时刻。"
                )
            else:
                plan_notes.append(
                    f"车组交路数据未提供 {focus_date} 的担当车次，无法据此查询该车组当日列车时刻。"
                )

    for (name, _params), result in zip(plan, results):
        ok = isinstance(result, ToolResult) and result.ok
        if ok:
            data.append({
                "tool": name,
                **({"query_context": dict(_params)} if name in {"ticket.price", "ticket.query"} and os.environ.get("APP_VARIANT", "main").lower() != "lm" else {}),
                "data": result.data,
                "text": result.text,
                "sources": list(result.sources),
                # 每条事实带自己的时效说明，避免不同工具间互相污染
                "note": result.note,
                # 数据完整性契约：命中/展示/是否截断/过滤条件/采样时刻
                "total": result.total,
                "shown": result.shown,
                "truncated": result.truncated,
                "filters": dict(result.filters or {}),
                "fetched_at": result.fetched_at,
                "integrity": result.integrity_line(),
            })
            sources.extend(result.sources)
        trace.append(f"{name}: {'ok' if ok else 'failed'}")
        if result.note:
            notes.append(f"[{name}] {result.note}")
        if not ok and result.error:
            if name in {"train.schedule", "emu.routing"} or (name in {"ticket.price", "ticket.query"} and os.environ.get("APP_VARIANT", "main").lower() != "lm"):
                display_errors.append({"tool": name, "train_code": str(_params.get("train") or ""),
                                       "query": str(_params.get("train") or _params.get("emu_no") or ""),
                                       "date": str(_params.get("date") or ""), "message": result.error,
                                       **({"query_context": dict(_params), "sources": list(result.sources),
                                           "fetched_at": result.fetched_at, "note": result.note, "data": result.data} if name in {"ticket.price", "ticket.query"} else {})})
            # 失败原因必须透传：否则生成层只能说"工具调用失败"（实测 F05/C06 被误述）
            notes.append(f"[{name}] 失败原因：{result.error}")

    # 计划层面的说明（"为何没查/缺什么"）与工具说明合并，让生成层如实转述
    note = join_clauses(plan_notes + notes) or (
        "已完成工具调用（部分数据源依赖外部服务，结果见 tool_trace）。"
    )
    response = {"data": data, "display_errors": display_errors, "sources": list(dict.fromkeys(sources)), "tool_trace": trace, "note": note}
    if (direct_ticket or direct_fare) and plan and all(name in {"ticket.query", "ticket.price"} for name, _ in plan):
        from app.pipeline.ticket_delivery import fragment
        fragments = []
        for (name, params), result in zip(plan, results):
            if name == "ticket.query":
                text = ticket_answer.render(params, result)
            else:
                text = result.text if result.ok else f"未取得票价结果：{result.error or '接口未提供结果'}"
                extra = [result.note]
                if result.sources:
                    extra.append("来源：" + "、".join(result.sources))
                text += "\n" + "\n".join(t for t in extra if t)
            fragments.append(fragment(name, params, result, text))
        response["direct_fragments"] = fragments
        response["direct_answer"] = "\n\n".join(f["text"] for f in fragments if f["text"])
        response["sources"] = list(dict.fromkeys(sources + [source for result in results for source in result.sources]))
    elif (direct_ticket or direct_fare) and ticket_reply:
        response["direct_answer"] = ticket_reply
    routing_target = (str(display_action.get("query") or "")
                      if isinstance(display_action, dict) and display_action.get("kind") == "emu_routing" else tgt)
    explicit_routing = intent == "emu_routing" or (isinstance(display_action, dict) and display_action.get("kind") == "emu_routing")
    if explicit_routing and _is_train_code(routing_target) and not is_emu_train_code(routing_target):
        response["direct_answer"] = (
            f"{routing_target} 是普速/非动车组车次。当前交路数据源 rail.re 不支持其交路或担当机车查询，"
            "因此暂时无法提供该信息。你仍可查询这趟列车的时刻和余票。"
        )
    # Pure structured railway receipts are already projected by the shared display
    # serializer. A generation-model outage must not invalidate those receipts.
    if (os.environ.get("APP_VARIANT", "main").lower() != "lm"
            and question_type == "realtime" and intent in {"schedule", "emu_routing"}
            and all(name in {"train.schedule", "emu.routing"} for name, _ in plan)
            and not response.get("direct_answer")):
        messages = list(dict.fromkeys(plan_notes))
        if plan:
            messages.append("查询结果及各项状态见下方卡片；无记录或查询失败不能据此判断停运。")
        elif not messages:
            messages.append("请补充具体车次或车组号后查询。")
        response["direct_answer"] = "\n\n".join(messages)
    return response
