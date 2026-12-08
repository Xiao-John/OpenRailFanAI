"""Offline railway lore, railfan slang, and railway basics lookup tool (`rail.lore`)."""
from __future__ import annotations

from app.data import rail_lore as lore_data
from app.tools.base import Tool, ToolResult


class RailLoreTool(Tool):
    name = "rail.lore"
    description = (
        "离线铁路知识与车迷黑话词典（本地库，不联网）：按关键词或分类查询车型外号、"
        "运转黑话、路局/段所简称与铁路基础知识（信号机、列控、编组、车次规则等）。"
    )

    async def invoke(self, params: dict) -> ToolResult:
        query = str(params.get("query") or params.get("q") or params.get("term") or "").strip()
        category = str(params.get("category") or "").strip()
        limit = max(1, min(15, int(params.get("limit") or 6)))
        items = lore_data.search_knowledge(query, category=category, limit=limit)
        if not items:
            return ToolResult(
                ok=False,
                status="empty",
                error=f"本地铁路词典未收录与「{query or category}」匹配的词条",
                note="未收录词条不可编造型号对应或技术参数。",
                total=0,
                shown=0,
            )
        lines = []
        for idx, it in enumerate(items, 1):
            aliases = f"（别名：{'、'.join(it['aliases'][:5])}）" if it.get("aliases") else ""
            ref = f"｜正式：{it['formal_ref']}" if it.get("formal_ref") else ""
            hint = f"｜语境：{it['usage_hint']}" if it.get("usage_hint") else ""
            lines.append(f"{idx}. {it['term']}{aliases}{ref}\n   {it['summary']}{hint}")
        return ToolResult(
            ok=True,
            data={"query": query, "category": category, "items": items},
            text="\n".join(lines),
            sources=["local:dict.db:rail_lore"],
            total=len(items),
            shown=len(items),
        )
