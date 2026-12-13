"""铁路线路（径路）查询工具。

数据源：黄河铁路网「中国铁路旅客径路查询」
        https://jprailfan.com/tools/dert/index.php?action=shrtroute

返回两站之间的**最短径路**，逐行给出：
    线路 | 车站全名 | 车站简称 | 车站电报码 | 里程(区间/累计)

这是 12306 与 rail.re 都不提供的数据（12306 无线路概念，rail.re 只有车次↔车组）。
典型问题："北京到上海走哪些线路""京沪线经过哪些站""A 到 B 多少公里"。

注意：该页面约 800KB（内含全国站名表），响应较慢，故使用更长的超时。
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from copy import deepcopy
import html as _html
import logging
import re
import threading
import time
from urllib.parse import quote


from app.config import get_settings
from app.data import rail_graph as _rail_graph
from app.tools._http import BROWSER_HEADERS, format_error, get_client, post_text
from app.tools.base import Tool, ToolResult

_log = logging.getLogger("railfan.tools")

_BASE = "https://jprailfan.com/tools/dert/index.php"

# 表头定位标记（页面内可能出现多次，见 `_candidate_tables`）
_TABLE_MARKER = "车站电报码"

# 行：<tr><td>线路</td><td>全名</td><td>简称</td><td>-电报码</td><td>区间km/总Xkm</td></tr>
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
# 里程："9km/总9km" 或 "0km"
_KM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*km")
_KM_TOTAL_RE = re.compile(r"总\s*(\d+(?:\.\d+)?)\s*km")


_SELECT_BLOCK_RE = re.compile(r"<select\b.*?</select>", re.I | re.S)


def _strip_selects(html: str) -> str:
    """去掉 <select>…</select>：desgroute 页把线路/车站下拉框嵌在结果表附近，
    不剥离会把 option 文本混进"线路/车站"单元格（实测）。"""
    return _SELECT_BLOCK_RE.sub(" ", html)


def _clean(cell: str) -> str:
    txt = _html.unescape(_TAG_RE.sub("", cell))
    return re.sub(r"\s+", " ", txt).strip()


def _balanced_table(html: str, start: int) -> str:
    """从 <table 起点做标签配平，返回该表完整子串（嵌套表也正确）。"""
    depth = 0
    i = start
    while i < len(html):
        nxt_open = html.find("<table", i)
        nxt_close = html.find("</table>", i)
        if nxt_close < 0:
            break
        if 0 <= nxt_open < nxt_close:
            depth += 1
            i = nxt_open + len("<table")
        else:
            depth -= 1
            i = nxt_close + len("</table>")
            if depth == 0:
                return html[start:i]
    return html[start:]


def _candidate_tables(html: str) -> list[str]:
    """返回**所有**含表头标记的表。

    早期实现只取 `车站电报码` 的**首次出现**，但实测该串在 817KB 页面里出现两次
    （站名列表表 + 径路结果表）：一旦顺序变化就会静默解析出 0 行。
    现在把所有候选都交给解析器，由"哪张表能解析出有效径路行"来决定。
    """
    out: list[str] = []
    marker = html.find(_TABLE_MARKER)
    while marker >= 0:
        start = html.rfind("<table", 0, marker)
        if start >= 0:
            table = _balanced_table(html, start)
            if table and table not in out:
                out.append(table)
        marker = html.find(_TABLE_MARKER, marker + 1)
    return out


def _extract_route_table(html: str) -> str:
    """兼容接口：返回首个候选表（真正的选择逻辑在 `parse_route_table`）。"""
    tables = _candidate_tables(html)
    return tables[0] if tables else ""


# 电报码：3 位大写字母（径路表内的有效车站）
_TELECODE_RE = re.compile(r"^[A-Z]{3}$")


def _parse_rows(table: str) -> list[dict]:
    """解析单张表为结构化行（仅接受「5 列 + 合法电报码」）。"""
    rows: list[dict] = []
    for tr in _ROW_RE.findall(table):
        cells = [_clean(c) for c in _CELL_RE.findall(tr)]
        if len(cells) != 5:
            continue
        line, station, short, telecode, mileage = cells
        telecode = telecode.lstrip("-").strip()
        if station in ("车站全名", "线路") or "里程" in mileage:
            continue
        # 过滤掉站名列表/提示文本：径路行必须有规范电报码
        if not _TELECODE_RE.match(telecode):
            continue

        km = None
        m = _KM_RE.search(mileage)
        if m:
            km = float(m.group(1))
        cum = None
        m2 = _KM_TOTAL_RE.search(mileage)
        if m2:
            cum = float(m2.group(1))       # 来自"总Xkm"：是累计里程，可信
        elif km is not None:
            cum = km                        # 起点行只有 "0km"（区间里程=累计里程）
        # 端点行允许里程缺失
        if km is None and cum is None:
            continue

        rows.append({
            "line": line,                 # 起点站该列为空
            "station": station,
            "short": short,
            "telecode": telecode,
            "km": km,
            "cum_km": cum,
            # 该行累计里程是否来自"总Xkm"（否则只是区间里程的近似）
            "cum_from_total": m2 is not None,
            "raw_mileage": mileage,
        })
    return rows


def parse_route_table(html: str) -> list[dict]:
    """解析径路结果表为结构化行列表（自动在多张候选表中取**最像径路的那张**）。

    每行：{line, station, short, telecode, km, cum_km, cum_from_total}
    """
    best: list[dict] = []
    for table in _candidate_tables(_strip_selects(html)):
        rows = _parse_rows(table)
        if len(rows) > len(best):
            best = rows
    return best


def _fmt_km(v: float | None) -> str:
    if v is None:
        return "?"
    return str(int(v)) if float(v).is_integer() else f"{v:g}"


# ============ 指定径路 / 按线路名查询（desgroute，2026-09-14 逆向接入）============
# 交互流程（实测）：
#   step1 POST {i:"", s0:<起始站>, d0:"0", key1:"提交"}      → 返回 <select name=r1>：该站的出发线路
#   step2 POST {i:"1", s0:<起始站>, d0:"0", r1:<线路>}       → 返回 <select name=s1>：**整条线的站序**
#   step3 POST {…, s1:<终点站>}                              → 返回"指定径路"结果表（含区间/累计里程）
# 收益：① 按线路名反查站序（F06）；② 既有线（普速）口径里程（F05：京沪线 北京→上海 = 1463km）

_DESGROUTE_URL = _BASE + "?action=desgroute"
_OPTION_RE = re.compile(r"<option value=([^>]*)>([^<]*)", re.I)
_SELECT_RE_TMPL = r'<select name={name}[^>]*>(.*?)</select>'
_HIDDEN_RE_TMPL = r'name={name}[^>]*value=([^ >]*)'
_LINE_LABEL_RE = re.compile(r"^(?P<name>[^(（]+)[(（](?P<from>[^\-—~－]+)[\-—~－](?P<to>[^)）]+)[)）]")

# 线路 → {stations, route, ...} 的进程内缓存（desgroute 每次 3 个 800KB 页面，必须缓存）
_LINE_CACHE: OrderedDict[tuple[str, str, str], tuple[float, dict]] = OrderedDict()
_LINE_CACHE_LOCK = threading.Lock()
_LINE_CACHE_LIMIT = 64


def _cached_line(key: tuple[str, str, str], ttl: int) -> dict | None:
    with _LINE_CACHE_LOCK:
        entry = _LINE_CACHE.get(key)
        if not entry:
            return None
        if time.monotonic() - entry[0] >= ttl:
            del _LINE_CACHE[key]
            return None
        _LINE_CACHE.move_to_end(key)
    return deepcopy(entry[1])


def _save_line(key: tuple[str, str, str], value: dict) -> None:
    snapshot = deepcopy(value)
    with _LINE_CACHE_LOCK:
        _LINE_CACHE[key] = (time.monotonic(), snapshot)
        _LINE_CACHE.move_to_end(key)
        while len(_LINE_CACHE) > _LINE_CACHE_LIMIT:
            _LINE_CACHE.popitem(last=False)


def _same_station(actual: str, requested: str) -> bool:
    # Exact match first. 北京 and 北京南 are different graph vertices.
    return actual == requested or actual.removesuffix("站") == requested.removesuffix("站")


def _matches_interval(rows: list[dict], start: str, end: str) -> bool:
    return (len(rows) >= 2 and _same_station(rows[0]["station"], start)
            and _same_station(rows[-1]["station"], end))


def _station_slice(stations: list[str], start: str, end: str) -> list[str]:
    first = next((i for i, name in enumerate(stations) if _same_station(name, start)), None)
    last = next((i for i, name in enumerate(stations) if _same_station(name, end)), None)
    if first is None or last is None or first == last:
        return []
    if first > last:
        return list(reversed(stations[last:first + 1]))
    return stations[first:last + 1]



def _select_options(html: str, name: str) -> list[tuple[str, str]]:
    m = re.search(_SELECT_RE_TMPL.format(name=name), html, re.S | re.I)
    if not m:
        return []
    return [(v.strip(), t.strip()) for v, t in _OPTION_RE.findall(m.group(1))]


def _hidden_value(html: str, name: str) -> str:
    m = re.search(_HIDDEN_RE_TMPL.format(name=name), html)
    return m.group(1) if m else ""


def normalize_line_name(raw: str) -> str:
    """把用户口语化的线路名归一到该站的线路名（"老京沪线"→"京沪线"、"京沪高铁"→"京沪高速线"）。"""
    s = (raw or "").strip()
    # 新长线、新兖线等线路的“新”是正式名称的一部分。
    s = re.sub(r"^(老|原|既有)", "", s)
    alias = {
        "京沪高铁": "京沪高速线", "京沪高速铁路": "京沪高速线",
        "京广高铁": "京广高速线", "京哈高铁": "京哈高速线",
        "京沪普速线": "京沪线", "京沪铁路": "京沪线",
    }
    return alias.get(s, s)


def _local_line_name(raw: str) -> str:
    local_name = re.sub(r"^(老|原|既有)", "", raw)
    return local_name if local_name.endswith(("高铁", "高速铁路")) else normalize_line_name(raw)


class RailComparisonTool(Tool):
    name = "rail.compare"
    description = "按同一份本地轨网对比最短、经由和指定线路的径路"

    async def invoke(self, params: dict) -> ToolResult:
        from app.data.rail_comparison import compare_routes
        try:
            options = await asyncio.to_thread(
                compare_routes, params["from_station"], params["to_station"],
                params.get("via_stations", []), _local_line_name(params.get("line", "")),
            )
        except (ValueError, KeyError) as exc:
            return ToolResult(ok=False, status="error", error=str(exc))
        available = [o for o in options if not o.get("error")]
        partial = len(available) < len(options) or any(o.get("is_partial") for o in options)
        parts = []
        for option in options:
            name = option.get("line") or ("经" + "、".join(option["via_stations"]) if option.get("via_stations") else "最短径路")
            option["label"] = name
            if option.get("error"):
                parts.append(f"{name}暂不可用")
                continue
            total = option["total_km"]
            distance = f"{total:g} km" if total is not None else "里程待核对"
            if option.get("is_partial"):
                distance = "已收录区间 " + distance
            if option.get("mileage_basis") == "passenger_tariff_route":
                distance += "（客运运价）"
            if "delta_km" in option:
                delta = option["delta_km"]
                distance += f"（{delta:+g} km）" if delta else "（同里程）"
            parts.append(f"{name} {distance}")
        return ToolResult(
            ok=bool(available), status="ok" if available else "error",
            error="" if available else "本地暂未找到可用径路，请核对起终点和离线资料。",
            text="，".join(parts) + "。", total=len(options), shown=len(available),
            sources=list(dict.fromkeys(src for o in available for src in o["sources"])),
            data={"options": options, "partial": partial},
        )


class RailLineStationsTool(Tool):
    """按线路名查站序与里程（黄河铁路网「指定径路查询」）。

    与 `rail.line`（两站间最短径路）互补：
    - `line` 给线路名 → 返回该线**完整站序**（F06）
    - `line` + `from_station`/`to_station` → 返回**指定径路**（可强制走既有线），含总里程（F05）
    """

    name = "rail.line_stations"
    description = "按线路名查询站序与里程（指定径路；可查既有线/普速口径里程）"

    async def _post(self, data: dict, timeout: float = 60.0) -> str:
        return await post_text(_DESGROUTE_URL, data, timeout=timeout)

    async def _resolve_line(
        self, line_name: str, entry_station: str = ""
    ) -> tuple[str, str, str, str] | None:
        """确定 (线路名, 起始站, 终点站, 线路下拉 value)。"""
        wanted = normalize_line_name(line_name)
        entries = [entry_station] if entry_station else []
        # 线路名里通常自带端点（"京沪线(北京-上海)"），据此挑一个入口站
        if not entries:
            for city in ("北京", "上海", "广州", "哈尔滨", "郑州", "西安", "成都", "昆明", "乌鲁木齐"):
                entries.append(city)
        for station in entries:
            html = await self._post({"i": "", "s0": station, "d0": "0", "key1": "提交"})
            for value, label in _select_options(html, "r1"):
                if value in ("0", ""):
                    continue
                m = _LINE_LABEL_RE.match(label)
                name = (m.group("name") if m else value).strip()
                if name == wanted or value == wanted or value == line_name:
                    frm = m.group("from").strip() if m else station
                    to = m.group("to").strip() if m else ""
                    return name, frm, to, value
        return None

    async def invoke(self, params: dict) -> ToolResult:
        line_raw = (params.get("line") or params.get("line_name") or params.get("target") or "").strip()
        if not line_raw:
            return ToolResult(ok=False, error="缺少参数：line（线路名，如 京沪线）")

        from_st = (params.get("from_station") or params.get("from") or "").strip()
        to_st = (params.get("to_station") or params.get("to") or "").strip()

        # Always consult the current SQLite snapshot before reusing a remote
        # answer. A dictionary update can add coverage or change mileage basis.
        if from_st and to_st and _same_station(from_st, to_st):
            return ToolResult(ok=False, error="发站与到站相同")
        local = await asyncio.to_thread(
            _rail_graph.local_line_stations,
            _local_line_name(line_raw),
            from_station=from_st,
            to_station=to_st,
        )
        if local and local.get("stations"):
            return self._to_result({**local, "line_query": line_raw}, line_raw, cached=False, local=True)

        settings = get_settings()
        cache_key = (normalize_line_name(line_raw), from_st, to_st)
        cached = _cached_line(cache_key, settings.rail_line_cache_ttl_s)
        if cached:
            return self._to_result(cached, line_raw, cached=True)

        try:
            resolved = await self._resolve_line(line_raw, entry_station=from_st)
        except Exception as e:  # noqa: BLE001
            return ToolResult(
                ok=False,
                error=f"线路查询失败：{format_error(e)}",
                note="黄河铁路网需境内网络；页面较大（约 800KB）",
            )
        if not resolved:
            return ToolResult(
                ok=False,
                error=f"未在径路库中找到线路：{line_raw}",
                note="请给出规范线路名（如 京沪线 / 京沪高速线 / 陇海线）",
            )
        name, line_from, line_to, line_value = resolved
        start = from_st or line_from
        end = to_st or line_to

        try:
            h2 = await self._post({"i": "1", "s0": start, "d0": "0", "r1": line_value, "key1": "提交"})
            stations = [
                t.replace("(●)", "").replace("（●）", "").strip()
                for _v, t in _select_options(h2, "s1")
                if t and "请先选择" not in t
            ]
            h3 = await self._post(
                {"i": "1", "s0": start, "d0": "0", "r1": line_value, "s1": end, "key1": "提交"}
            )
            rows = parse_route_table(h3)
        except Exception as e:  # noqa: BLE001
            return ToolResult(
                ok=False,
                error=f"指定径路查询失败：{format_error(e)}",
                note="线路存在但明细获取失败；可稍后重试",
            )

        if start and end:
            if rows and not _matches_interval(rows, start, end):
                return ToolResult(ok=False, error=f"{name} 返回的径路与 {start} → {end} 不符，请核对站名")
            stations = _station_slice(stations, start, end) or [row["station"] for row in rows]
        if not rows and not stations:
            return ToolResult(
                ok=False,
                error=f"未取到 {name} 的站序或径路明细",
                note="页面结构可能已变化",
            )

        payload = {
            "line": name,
            "line_query": line_raw,
            "from_station": start,
            "to_station": end,
            "stations": stations,
            "route": rows,
        }
        _save_line(cache_key, payload)
        return self._to_result(payload, line_raw, cached=False)

    def _to_result(self, payload: dict, line_raw: str, *, cached: bool, local: bool = False) -> ToolResult:
        name = payload["line"]
        stations = payload.get("stations") or []
        rows = payload.get("route") or []
        total_km = rows[-1]["cum_km"] if rows and rows[-1].get("cum_from_total") else None
        geometry = payload.get("mileage_basis") == "osm_track_geometry"

        partial = payload.get("is_partial", False)
        coverage = "已收录区间" if partial else "全程"
        count_label = "已收录" if partial else "共"
        parts = [f"线路 {name}：{count_label} {len(stations)} 站" if stations else f"线路 {name}"]
        if total_km is not None:
            km_label = "轨道几何里程" if geometry else "客运运价里程"
            parts.append(f"{payload['from_station']}→{payload['to_station']} {coverage} {_fmt_km(total_km)} km（{km_label}）")
        text = "；".join(parts) + "。"
        if stations:
            text += "\n站序：" + " → ".join(stations[:60]) + ("…" if len(stations) > 60 else "")
        if rows:
            text += "\n里程明细：\n" + "\n".join(
                f"{i+1}. [{r['line'] or '起点'}] {r['station']}"
                + (f"（{r['telecode']}）" if r.get("telecode") else "")
                + f"{r['raw_mileage']}"
                for i, r in enumerate(rows)
            )

        if local:
            src = "local://dict.db/line_station"
            note = ("本地线路资料来自 OpenStreetMap 与 GTFS，显示轨道几何里程。" if geometry
                    else "本地线路资料来自黄河铁路网，显示客运运价里程。")
            if partial:
                endpoints = " → ".join(payload.get("known_endpoints", []))
                note += " 本地仅收录部分站序。" + (f" 线路起讫站为 {endpoints}。" if endpoints else "")
        else:
            src = _DESGROUTE_URL
            note = (
                f"黄河铁路网「指定径路查询」（{line_raw}→{name}）；"
                "**指定径路**给出的是该线路口径（既有线/普速）的里程，与两站间最短径路（可能走高线）不同"
            )
        if not rows:
            note += " 本次仅取得站序。"
        elif total_km is None:
            note += " 缺少完整累计里程。"
        if cached:
            note += "；结果来自缓存"
        return ToolResult(
            ok=True,
            data=payload,
            text=text,
            sources=[src],
            note=note,
            total=len(stations) or None,
            shown=len(stations) or None,
        )


class RailLineTool(Tool):
    name = "rail.line"
    description = "查询两站间铁路最短径路（途经线路、车站序列与里程）"

    async def _fetch(self, from_st: str, to_st: str, settings) -> str:
        url = f"{_BASE}?action=shrtroute&startstat={quote(from_st, safe='')}&endstat={quote(to_st, safe='')}"
        client = await get_client()
        resp = await client.get(
            url,
            headers=BROWSER_HEADERS,
            timeout=max(settings.http_timeout, 30.0),   # 页面约 800KB
        )
        resp.raise_for_status()
        return resp.text

    async def invoke(self, params: dict) -> ToolResult:
        settings = get_settings()
        from_st = (params.get("from_station") or params.get("from") or "").strip()
        to_st = (params.get("to_station") or params.get("to") or "").strip()

        if not from_st or not to_st:
            return ToolResult(
                ok=False,
                error="缺少参数：from_station / to_station（发站与到站）",
                note="例如：from_station=北京, to_station=上海",
            )
        via = params.get("via_stations", [])
        if (not isinstance(via, list) or len(via) > _rail_graph.MAX_VIA_STATIONS
                or any(not isinstance(station, str) or not station.strip() for station in via)):
            return ToolResult(ok=False, error=f"请按顺序提供最多 {_rail_graph.MAX_VIA_STATIONS} 个经由站")
        stops = (from_st, *(station.strip() for station in via), to_st)
        if any(a == b for a, b in zip(stops, stops[1:])):
            return ToolResult(ok=False, error="相邻站点不能相同" if via else "发站与到站相同")

        # Graph loading and path finding can take hundreds of milliseconds on
        # first use. Do not stall chat streaming or other workbench requests.
        local, local_error = await asyncio.to_thread(
            _rail_graph.query_route, stops[0], stops[-1],
            via_stations=stops[1:-1], include_geometry="mode" in params,
        )
        if local:
            rows = [
                {k: v for k, v in row.items() if k not in ("km_raw", "cum_km_raw")}
                for row in local["route"]
            ]
            used = (rows[0]["station"], *local.get("via_stations", []), rows[-1]["station"])
            return _route_result(
                rows, local["lines"], local["total_km"], True, stops, used,
                source="local://dict.db/rail_graph",
                note="基于 OpenStreetMap 与 GTFS 轨网，含站场连接估算。轨网节点不代表列车停站，已排除标明仅货运的轨道。",
                extra={"source": "local_osm_graph", "mileage_basis": "osm_track_geometry",
                       "via_stations": local.get("via_stations", []), "geometry": local.get("geometry", [])},
            )
        if local_error.startswith(_rail_graph.DUPLICATE_STATION_ERROR):
            return ToolResult(ok=False, error=local_error)

        # The remote endpoint only supports two endpoints. A direct result
        # cannot satisfy a via constraint, even if a single leg was reachable.
        if via:
            return ToolResult(ok=False, error=local_error, note="经由站查询使用本地轨网，请核对车站全名与离线资料。")

        attempts = [stops]
        canonical = await asyncio.to_thread(_rail_graph.remote_station_names, from_st, to_st)
        if canonical != stops and canonical[0] != canonical[1]:
            attempts.append(canonical)
        last_error = ""
        for f, t in attempts:
            try:
                html = await self._fetch(f, t, settings)
            except Exception as exc:
                last_error = f"径路查询失败：{format_error(exc)}"
                continue
            rows = parse_route_table(html)
            if not rows:
                continue
            if not _matches_interval(rows, f, t):
                last_error = f"在线径路与 {f} → {t} 的起终点不符"
                continue

            lines: list[str] = []
            for row in rows:
                if row["line"] and (not lines or lines[-1] != row["line"]):
                    lines.append(row["line"])

            # A bare "400km" on the last row is a segment, not a total.
            # Accumulate only from a confirmed earlier point, or the origin.
            total = 0.0
            for row in rows[1:]:
                if row["cum_from_total"]:
                    total = row["cum_km"]
                elif row["km"] is not None:
                    total += row["km"]
                    row["cum_km"] = round(total, 3)
            confident = bool(rows[-1]["cum_from_total"])
            note = "黄河铁路网旅客径路资料，显示客运运价里程。"
            if not confident:
                note += " 末段缺少累计里程，按区间里程累加得出近似值。"
            return _route_result(
                rows, lines, rows[-1]["cum_km"], confident, stops, (f, t),
                source=f"{_BASE}?action=shrtroute&startstat={quote(f, safe='')}&endstat={quote(t, safe='')}",
                note=note, extra={"mileage_basis": "passenger_tariff_route"},
            )
        if last_error:
            return ToolResult(ok=False, error=last_error, note=local_error)
        return ToolResult(ok=False, error=f"未查询到 {from_st} → {to_st} 的径路", note=local_error)


def _route_result(
    rows: list[dict], lines: list[str], total_km: float, confident: bool,
    requested: tuple[str, ...], used: tuple[str, ...], *, source: str, note: str, extra: dict,
) -> ToolResult:
    if requested != used:
        note += " 站名已规范化为 " + " → ".join(used)
    chain = []
    for i, row in enumerate(rows):
        if row["line"] and (i == 0 or rows[i - 1]["line"] != row["line"]):
            chain.append(f"[{row['line']}]")
        chain.append(row["station"])
    stops = [rows[0]["station"], *extra.get("via_stations", []), rows[-1]["station"]]
    heading = " → ".join(stops)
    distance = ("全程 " if confident else "全程近似值 ") + _fmt_km(total_km) + " km"
    details = [
        f"{i+1}. [{row['line'] or '起点'}] {row['station']}"
        + (f"（{row['telecode']}）" if row.get("telecode") else "")
        + row["raw_mileage"] for i, row in enumerate(rows)
    ]
    text = (
        f"{heading}：{distance}，共 {len(rows)} 个节点。\n"
        "线路序列：" + " → ".join(lines) + "\n"
        "径路：" + " → ".join(chain[:60]) + ("…" if len(chain) > 60 else "")
        + "\n\n里程明细：\n" + "\n".join(details)
    )
    return ToolResult(
        ok=True,
        data={
            "from_station": rows[0]["station"], "to_station": rows[-1]["station"],
            "query_from": requested[0], "query_to": requested[-1],
            "used_from": used[0], "used_to": used[-1],
            "total_km": total_km, "total_km_confident": confident,
            "line_count": len(lines), "station_count": len(rows), "lines": lines,
            "route": rows, **extra,
        },
        text=text, sources=[source], note=note, total=len(rows), shown=len(rows),
    )
