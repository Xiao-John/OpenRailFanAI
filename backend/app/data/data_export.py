"""Safe, parameterized local `dict.db` filtered export engine (CSV default, plus JSON/JSONL).

Serves BOTH:
  - Human Workbench UI (`/api/data-export/datasets`, `/preview`, `/download`)
  - Agent tool (`local_data_export` / `data.export`)
"""
from __future__ import annotations

from contextlib import closing
import csv
from dataclasses import dataclass
import io
import json
import re
import sqlite3
from typing import Any

from app.data.dict import db_path

MAX_EXPORT_ROWS = 10_000
DEFAULT_EXPORT_ROWS = 500
MAX_PREVIEW_ROWS = 25


@dataclass(frozen=True)
class DatasetSpec:
    id: str
    label: str
    table: str
    description: str
    columns: tuple[str, ...]
    keyword_columns: tuple[str, ...]
    filter_fields: tuple[tuple[str, str], ...]  # (field_name, chinese_label)
    default_sort: str


DATASETS: dict[str, DatasetSpec] = {
    "emu_archive": DatasetSpec(
        id="emu_archive",
        label="全国动车组配属档案",
        table="emu_archive",
        description="全国 4,600+ 组动车组车型、配属路局、动车所、编组与状态",
        columns=("trainset_no", "model", "sub_model", "series", "family", "manufacturer", "formation", "bureau", "depot", "status", "display_name"),
        keyword_columns=("trainset_no", "display_name", "model", "sub_model", "bureau", "depot", "manufacturer"),
        filter_fields=(("bureau", "路局"), ("depot", "动车所"), ("model", "车型"), ("series", "系列"), ("manufacturer", "制造厂"), ("status", "状态")),
        default_sort="trainset_no",
    ),
    "station_profile": DatasetSpec(
        id="station_profile",
        label="全国铁路车站档案",
        table="station_profile",
        description="全国 9,500+ 座车站名称、电报码、拼音、TMIS 码、路局与地区",
        columns=("station", "telecode", "pinyin", "tmjs_no", "bureau", "region", "is_settlement", "restriction"),
        keyword_columns=("station", "telecode", "pinyin", "bureau", "region"),
        filter_fields=(("bureau", "路局"), ("region", "地区"), ("telecode", "电报码"), ("is_settlement", "结算站")),
        default_sort="station",
    ),
    "photo_spot_clean": DatasetSpec(
        id="photo_spot_clean",
        label="全国精选拍车机位",
        table="photo_spot_clean",
        description="双模型交叉校验的全国拍车机位（含城市、状态、车站、线路、光线与焦段）",
        columns=("spot_id", "name", "city", "status", "stations_json", "lines_json", "lighting", "focal_length", "location_hint", "access_and_safety", "pub_time", "url"),
        keyword_columns=("name", "city", "location_hint", "stations_json", "lines_json", "access_and_safety"),
        filter_fields=(("city", "城市"), ("status", "状态(active/fenced_or_closed/uncertain)"), ("stations_json", "关联车站"), ("lines_json", "关联线路")),
        default_sort="city",
    ),
    "rail_lore": DatasetSpec(
        id="rail_lore",
        label="铁路热梗与基础知识库",
        table="rail_lore",
        description="车型外号、运转黑话、路局简称与铁路科普词条",
        columns=("term", "aliases", "category", "formal_ref", "summary", "usage_hint", "mentions", "confidence"),
        keyword_columns=("term", "aliases", "formal_ref", "summary", "usage_hint"),
        filter_fields=(("category", "分类"), ("formal_ref", "正式对应"), ("confidence", "置信度")),
        default_sort="mentions",
    ),
    "line_station": DatasetSpec(
        id="line_station",
        label="全国线路沿线站序",
        table="line_station",
        description="各铁路线路沿线车站顺序、电报码、路局与站间里程",
        columns=("line", "seq", "station", "telecode", "bureau", "region", "dist_from_start", "dist_adjacent"),
        keyword_columns=("line", "station", "telecode", "bureau", "region"),
        filter_fields=(("line", "线路名"), ("bureau", "路局"), ("region", "地区"), ("station", "车站")),
        default_sort="line",
    ),
    "line_master": DatasetSpec(
        id="line_master",
        label="全国铁路线路汇总",
        table="line_master",
        description="线路名称、起讫站、总里程与备注",
        columns=("line", "from_station", "to_station", "mileage_km", "remark"),
        keyword_columns=("line", "from_station", "to_station", "remark"),
        filter_fields=(("line", "线路名"), ("from_station", "起点站"), ("to_station", "终点站")),
        default_sort="line",
    ),
    "g_stop": DatasetSpec(
        id="g_stop",
        label="GTFS 车站坐标表",
        table="g_stop",
        description="GTFS 车站编号、站名与经纬度坐标",
        columns=("stop_id", "name", "lat", "lon"),
        keyword_columns=("stop_id", "name"),
        filter_fields=(("name", "站名"), ("stop_id", "站点ID")),
        default_sort="name",
    ),
    "g_trip": DatasetSpec(
        id="g_trip",
        label="GTFS 图定车次表",
        table="g_trip",
        description="离线 GTFS 车次列表（自动过滤虚拟占位车次）",
        columns=("trip_id", "short_name", "route_id"),
        keyword_columns=("short_name", "route_id", "trip_id"),
        filter_fields=(("short_name", "车次/字头"), ("route_id", "线路ID")),
        default_sort="short_name",
    ),
}


def list_datasets() -> list[dict[str, Any]]:
    path = db_path()
    out: list[dict[str, Any]] = []
    if not path.exists():
        return out
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for spec in DATASETS.values():
            if spec.table not in present:
                continue
            where = "WHERE is_dummy = 0" if spec.table == "g_trip" else ""
            total = int(conn.execute(f'SELECT COUNT(*) FROM "{spec.table}" {where}').fetchone()[0])
            out.append({
                "id": spec.id,
                "label": spec.label,
                "description": spec.description,
                "total_rows": total,
                "columns": list(spec.columns),
                "filter_fields": [{"field": f, "label": lbl} for f, lbl in spec.filter_fields],
            })
    return out


def _split_multi(val: str) -> list[str]:
    return [p.strip() for p in re.split(r"[,，|；;]+", val) if p.strip()]


def query_dataset(
    dataset: str,
    *,
    keyword: str = "",
    filters: dict[str, Any] | None = None,
    columns: list[str] | None = None,
    sort_by: str = "",
    sort_dir: str = "asc",
    limit: int = DEFAULT_EXPORT_ROWS,
) -> dict[str, Any]:
    spec = DATASETS.get((dataset or "").strip())
    if spec is None:
        raise ValueError(f"不支持的数据集：{dataset}（可选：{', '.join(DATASETS)}）")
    path = db_path()
    if not path.exists():
        raise ValueError("本地离线数据库 dict.db 尚未就绪")

    # Validate columns against allowlist
    if columns:
        selected_cols = [c for c in columns if c in spec.columns]
        if not selected_cols:
            raise ValueError(f"所选列不在 {spec.id} 允许范围内")
    else:
        selected_cols = list(spec.columns)

    allowed_filter_cols = set(spec.columns)
    where_clauses: list[str] = []
    params: list[Any] = []

    if spec.table == "g_trip":
        where_clauses.append("is_dummy = 0")

    kw = (keyword or "").strip()
    if kw:
        kw_parts = []
        for col in spec.keyword_columns:
            kw_parts.append(f'CAST("{col}" AS TEXT) LIKE ?')
            params.append(f"%{kw}%")
        where_clauses.append("(" + " OR ".join(kw_parts) + ")")

    # Allow convenient alias mapping for photo_spot_clean filters
    field_aliases = {"line": "lines_json", "station": "stations_json"} if spec.id == "photo_spot_clean" else {}
    for raw_k, raw_v in (filters or {}).items():
        if raw_v is None:
            continue
        val_str = str(raw_v).strip()
        if not val_str:
            continue
        col = field_aliases.get(raw_k, raw_k)
        if col not in allowed_filter_cols:
            raise ValueError(f"不支持的筛选字段：{raw_k}")
        parts = _split_multi(val_str)
        if not parts:
            continue
        sub = []
        for p in parts:
            if spec.id == "g_trip" and col == "short_name" and len(p) == 1 and p.isalpha():
                sub.append(f'UPPER("{col}") LIKE ?')
                params.append(f"{p.upper()}%")
            else:
                sub.append(f'CAST("{col}" AS TEXT) LIKE ?')
                params.append(f"%{p}%")
        where_clauses.append("(" + " OR ".join(sub) + ")")

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    order_col = sort_by if sort_by in spec.columns else spec.default_sort
    order_dir = "DESC" if str(sort_dir or "").lower() == "desc" or (not sort_by and order_col == "mentions") else "ASC"
    order_sql = f'ORDER BY "{order_col}" {order_dir}'
    if spec.id == "line_station" and order_col == "line":
        order_sql = 'ORDER BY "line" ASC, "seq" ASC'

    safe_limit = max(1, min(MAX_EXPORT_ROWS, int(limit or DEFAULT_EXPORT_ROWS)))
    cols_sql = ", ".join(f'"{c}"' for c in selected_cols)

    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (spec.table,)).fetchone()
        if not exists:
            raise ValueError(f"本地数据库缺少 {spec.table} 表，请先更新离线数据包")
        total_matched = int(conn.execute(f'SELECT COUNT(*) FROM "{spec.table}" {where_sql}', params).fetchone()[0])
        raw_rows = conn.execute(
            f'SELECT {cols_sql} FROM "{spec.table}" {where_sql} {order_sql} LIMIT ?',
            (*params, safe_limit),
        ).fetchall()

    rows = [dict(zip(selected_cols, r)) for r in raw_rows]
    return {
        "dataset": spec.id,
        "label": spec.label,
        "columns": selected_cols,
        "total_matched": total_matched,
        "exported_rows": len(rows),
        "truncated": total_matched > len(rows),
        "rows": rows,
    }


def serialize_export(result: dict[str, Any], fmt: str = "csv") -> tuple[bytes, str, str]:
    """Serialize query result to UTF-8-BOM CSV (default), JSON, or JSONL."""
    fmt_low = (fmt or "csv").strip().lower()
    dataset = result["dataset"]
    cols = result["columns"]
    rows = result["rows"]

    if fmt_low == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in r.items()})
        # UTF-8 with BOM so Excel/WPS on Windows & Android displays Chinese cleanly
        data = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return data, "text/csv; charset=utf-8", f"openrailfanai_{dataset}.csv"
    if fmt_low == "jsonl":
        text = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else "")
        return text.encode("utf-8"), "application/x-ndjson; charset=utf-8", f"openrailfanai_{dataset}.jsonl"
    if fmt_low == "json":
        text = json.dumps(
            {
                "dataset": dataset,
                "label": result["label"],
                "total_matched": result["total_matched"],
                "exported_rows": result["exported_rows"],
                "columns": cols,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
        return text.encode("utf-8"), "application/json; charset=utf-8", f"openrailfanai_{dataset}.json"
    raise ValueError(f"不支持的导出格式：{fmt}（可选 csv / json / jsonl）")
