"""Agent tool for filtered local database export (`data.export` / `local_data_export`)."""
from __future__ import annotations

from app.data import data_export
from app.tools.base import Tool, ToolResult


class DataExportTool(Tool):
    name = "data.export"
    description = (
        "从本地离线数据库（dict.db）按条件筛选并导出指定数据，默认 CSV 格式。"
        "支持数据集：emu_archive（动车组档案）、station_profile（车站档案）、photo_spot_clean（精选机位）、"
        "rail_lore（铁路热梗与科普）、line_station（线路站序）、line_master（线路汇总）、g_stop、g_trip。"
    )

    async def invoke(self, params: dict) -> ToolResult:
        dataset = str(params.get("dataset") or "").strip()
        keyword = str(params.get("keyword") or "").strip()
        filters = params.get("filters") if isinstance(params.get("filters"), dict) else {}
        columns = params.get("columns") if isinstance(params.get("columns"), list) else None
        sort_by = str(params.get("sort_by") or "").strip()
        sort_dir = str(params.get("sort_dir") or "asc").strip()
        limit = int(params.get("limit") or data_export.DEFAULT_EXPORT_ROWS)
        fmt = str(params.get("format") or "csv").strip().lower()

        try:
            res = data_export.query_dataset(
                dataset,
                keyword=keyword,
                filters=filters,
                columns=columns,
                sort_by=sort_by,
                sort_dir=sort_dir,
                limit=limit,
            )
            raw_bytes, mime, filename = data_export.serialize_export(res, fmt=fmt)
        except ValueError as exc:
            return ToolResult(ok=False, status="error", error=str(exc))

        if res["exported_rows"] == 0:
            return ToolResult(
                ok=False,
                status="empty",
                error=f"在「{res['label']}」中未筛出符合条件的记录",
                total=0,
                shown=0,
            )

        preview = res["rows"][:10]
        preview_lines = [
            f"数据集：{res['label']}（{res['dataset']}）",
            f"命中：{res['total_matched']} 条｜本次导出：{res['exported_rows']} 条｜格式：{fmt.upper()}｜文件名：{filename}（{len(raw_bytes):,} 字节）",
            "前几条预览：",
        ]
        for idx, row in enumerate(preview, 1):
            parts = [f"{k}={v}" for k, v in list(row.items())[:5] if v not in (None, "")]
            preview_lines.append(f"  {idx}. " + "｜".join(parts))

        # Include compact CSV text when small enough (<= 16 KB) so the user/model can inspect directly
        inline_text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff") if len(raw_bytes) <= 16_384 else ""
        return ToolResult(
            ok=True,
            data={
                "dataset": res["dataset"],
                "label": res["label"],
                "format": fmt,
                "mime": mime,
                "filename": filename,
                "size_bytes": len(raw_bytes),
                "total_matched": res["total_matched"],
                "exported_rows": res["exported_rows"],
                "truncated": res["truncated"],
                "columns": res["columns"],
                "preview_rows": preview,
                "query_params": {
                    "dataset": dataset,
                    "keyword": keyword,
                    "filters": filters,
                    "columns": columns or [],
                    "sort_by": sort_by,
                    "sort_dir": sort_dir,
                    "limit": limit,
                    "format": fmt,
                },
                "inline_content": inline_text,
            },
            text="\n".join(preview_lines),
            sources=[f"local:dict.db:{res['dataset']}"],
            total=res["total_matched"],
            shown=res["exported_rows"],
        )
