"""历史正晚点统计查询工具（CloudFront 镜像的 12306 逐站实绩归档）。

数据源：https://d3ozxrdoeaixxv.cloudfront.net/delays/summary.json
按车次或车站查询近 30 天历史准点率、平均晚点、P50 / P90 / 最大晚点及样本数；
不传车次与车站时，返回近期晚点最显著的车次/车站榜单。
"""
from __future__ import annotations

import os
import time
from typing import Any

import httpx

from app.tools.base import Tool, ToolResult

DEFAULT_SUMMARY_URLS = (
    "https://d3ozxrdoeaixxv.cloudfront.net/delays/summary.json",
    "https://railfanai.pages.dev/delays/summary.json",
)
_CACHE_TTL_S = 900.0
_CACHE: tuple[float, dict[str, Any]] | None = None


def _summary_urls() -> tuple[str, ...]:
    env = (os.environ.get("ORFA_DELAY_SUMMARY_URL") or "").strip()
    return (env, *DEFAULT_SUMMARY_URLS) if env else DEFAULT_SUMMARY_URLS


async def fetch_delay_summary(*, force: bool = False) -> dict[str, Any]:
    global _CACHE
    now = time.time()
    if not force and _CACHE is not None and now - _CACHE[0] < _CACHE_TTL_S:
        return _CACHE[1]
    last_err: Exception | None = None
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        for url in _summary_urls():
            try:
                resp = await client.get(url, headers={"User-Agent": "OpenRailFanAI/delay-history"})
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict) and "trains" in data:
                    _CACHE = (now, data)
                    return data
            except Exception as exc:  # noqa: BLE001
                last_err = exc
    raise ValueError(f"历史正晚点汇总拉取失败：{last_err or '格式无效'}")


def _format_rate(val: Any) -> str:
    try:
        return f"{float(val) * 100:.1f}%"
    except (TypeError, ValueError):
        return "-"


class DelayHistoryTool(Tool):
    name = "train.delay_history"
    description = (
        "查询中国铁路列车或车站的历史正晚点统计（近30天准点率、平均晚点、P50/P90/最大晚点分钟数）。"
        "可传 train（车次如 G1、C125）或 station（站名或电报码如 北京南、VNP）；都不传时返回晚点排行。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "train": {"type": "string", "description": "车次号，如 G1、C125、Z166（可选）"},
            "station": {"type": "string", "description": "车站名或电报码，如 北京南、VNP（可选）"},
            "top": {"type": "integer", "description": "返回榜单条数，默认 10（可选）"},
        },
        "required": [],
    }

    async def invoke(self, params: dict[str, Any]) -> ToolResult:
        result = await self._query(params)
        if not result.ok:
            return result
        data = result.data
        meta = data["meta"]
        dates = sorted(str(v) for v in meta["dates_covered"])
        coverage = f"{dates[0]} 至 {dates[-1]}，共 {len(dates)} 天" if dates else "覆盖日期未知"
        lines = [f"历史正晚点 · {coverage} · 12306 停站样本"]
        if "found" in data:
            lines.append(result.note)
            if not data["found"]:
                result.status = "empty"
        else:
            for key, title in (("top_delayed_trains", "车次"), ("top_delayed_stations", "车站")):
                if data[key]:
                    lines.append(f"{title}平均晚点排行")
                for i, row in enumerate(data[key], 1):
                    label = row.get("train") or row.get("name") or row.get("station_code")
                    lines.append(f"{i}. {label} · 平均 {row['avg_delay_min']} 分 · 准点率 "
                                 f"{_format_rate(row['ontime_rate'])} · {row['samples']} 个样本")
            if len(lines) == 1:
                result.status = "empty"
                lines.append("本期暂无停站记录。")
        result.text = "\n".join(lines)
        result.fetched_at = meta["generated_at"]
        return result

    async def _query(self, params: dict[str, Any]) -> ToolResult:
        train = str(params.get("train") or "").strip().upper()
        station = str(params.get("station") or "").strip()
        try:
            top = max(1, min(30, int(params.get("top") or 10)))
        except (TypeError, ValueError):
            top = 10

        try:
            summary = await fetch_delay_summary()
        except Exception:
            return ToolResult(ok=False, error="历史正晚点归档暂时不可用，请稍后重试。")

        dates = summary.get("dates_covered") or []
        gen_at = summary.get("generated_at") or ""
        trains_map: dict[str, dict] = summary.get("trains") or {}
        stations_map: dict[str, dict] = summary.get("stations") or {}

        meta = {
            "window_days": summary.get("window_days", 30),
            "dates_covered": dates,
            "generated_at": gen_at,
            "trains_covered": len(trains_map),
            "stations_covered": len(stations_map),
            "source": "12306 逐站正晚点实绩归档（CloudFront 镜像）",
        }

        if train:
            stat = trains_map.get(train)
            if not stat:
                return ToolResult(
                    ok=True,
                    data={"query": {"train": train}, "found": False, "meta": meta},
                    note=f"近 {meta['window_days']} 天归档（覆盖 {len(dates)} 天、{len(trains_map)} 趟车）中暂未收录 {train} 的正晚点样本。",
                )
            note = (
                f"{train} 近 {meta['window_days']} 天历史正晚点（{stat['samples']} 个停站样本）："
                f"准点率 {_format_rate(stat['ontime_rate'])}，平均晚点 {stat['avg_delay_min']} 分，"
                f"P50={stat['p50_min']} 分，P90={stat['p90_min']} 分，最大 {stat['max_min']} 分。"
            )
            return ToolResult(
                ok=True,
                data={"query": {"train": train}, "found": True, "train": train, "stats": stat, "meta": meta},
                note=note,
            )

        if station:
            key_up = station.upper()
            match_code = None
            match_stat = None
            if key_up in stations_map:
                match_code, match_stat = key_up, stations_map[key_up]
            else:
                norm = station.removesuffix("站")
                for sc, st in stations_map.items():
                    if str(st.get("name") or "").removesuffix("站") == norm:
                        match_code, match_stat = sc, st
                        break
            if not match_stat:
                return ToolResult(
                    ok=True,
                    data={"query": {"station": station}, "found": False, "meta": meta},
                    note=f"归档中暂未收录 {station} 的正晚点样本。",
                )
            sname = match_stat.get("name") or match_code
            note = (
                f"{sname}（{match_code}）近 {meta['window_days']} 天正晚点（{match_stat['samples']} 个样本）："
                f"准点率 {_format_rate(match_stat['ontime_rate'])}，平均晚点 {match_stat['avg_delay_min']} 分，"
                f"P90={match_stat['p90_min']} 分，最大 {match_stat['max_min']} 分。"
            )
            return ToolResult(
                ok=True,
                data={
                    "query": {"station": station},
                    "found": True,
                    "station_code": match_code,
                    "station_name": sname,
                    "stats": match_stat,
                    "meta": meta,
                },
                note=note,
            )

        # Leaderboard mode
        top_trains = sorted(
            trains_map.items(),
            key=lambda kv: (kv[1].get("avg_delay_min", 0), kv[1].get("max_min", 0)),
            reverse=True,
        )[:top]
        top_stations = sorted(
            stations_map.items(),
            key=lambda kv: (kv[1].get("avg_delay_min", 0), kv[1].get("max_min", 0)),
            reverse=True,
        )[:top]
        return ToolResult(
            ok=True,
            data={
                "meta": meta,
                "top_delayed_trains": [{"train": k, **v} for k, v in top_trains],
                "top_delayed_stations": [{"station_code": k, **v} for k, v in top_stations],
            },
            note=f"已载入近 {meta['window_days']} 天正晚点归档（覆盖 {len(dates)} 天、{len(trains_map)} 趟车、{len(stations_map)} 个车站）。",
        )
