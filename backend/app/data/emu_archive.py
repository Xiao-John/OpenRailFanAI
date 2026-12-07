"""Local offline China EMU fleet allocation archive (sourced from zengliang141/EMU-Archive).

Provides instant offline lookup of trainset model, railway bureau, depot,
operation depot (动车所), manufacturer, and formation for 4,600+ CRH/CR units.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

TABLES = ("emu_archive",)

SCHEMA = """
-- 动车组配属档案（来源：EMU-Archive 离线库）
CREATE TABLE IF NOT EXISTS emu_archive (
    emu_key         TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL,
    trainset_no     TEXT,
    model           TEXT,
    sub_model       TEXT,
    series          TEXT,
    family          TEXT,
    manufacturer    TEXT,
    formation       TEXT,
    bureau          TEXT,
    depot           TEXT,
    operation_depot TEXT,
    status          TEXT,
    remark          TEXT,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS ix_emu_archive_model ON emu_archive(model);
CREATE INDEX IF NOT EXISTS ix_emu_archive_bureau ON emu_archive(bureau);
CREATE INDEX IF NOT EXISTS ix_emu_archive_op_depot ON emu_archive(operation_depot);
"""

_NON_ALNUM_RE = re.compile(r"[^0-9A-Za-z]+")


def normalize_emu_key(raw: str) -> str:
    """Normalize display or compact EMU number to compact uppercase key (e.g. CR400BFA5054)."""
    return _NON_ALNUM_RE.sub("", (raw or "").strip()).upper()


def _db_path() -> Path:
    from app.data import dict as dict_mod

    return dict_mod.db_path()


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {
        "emu_key": row["emu_key"],
        "display_name": row["display_name"],
        "trainset_no": row["trainset_no"] or "",
        "model": row["model"] or "",
        "sub_model": row["sub_model"] or "",
        "series": row["series"] or "",
        "family": row["family"] or "",
        "manufacturer": row["manufacturer"] or "",
        "formation": row["formation"] or "",
        "bureau": row["bureau"] or "",
        "depot": row["depot"] or "",
        "operation_depot": row["operation_depot"] or "",
        "status": row["status"] or "",
        "remark": row["remark"] or "",
    }


def lookup_emu(emu_no: str, *, db_path: Path | None = None) -> dict | None:
    """Exact lookup of a single EMU trainset by compact or hyphenated code."""
    key = normalize_emu_key(emu_no)
    if not key:
        return None
    path = db_path or _db_path()
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return None
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='emu_archive'"
        ).fetchone()
        if not has_table:
            return None
        row = conn.execute("SELECT * FROM emu_archive WHERE emu_key = ?", (key,)).fetchone()
        return _row_to_dict(row) if row else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def lookup_prefix(prefix: str, *, limit: int = 30, db_path: Path | None = None) -> tuple[int, list[dict]]:
    """Lookup EMU trainsets matching a model/series prefix (e.g. CR400BFZ).

    Returns `(total_matching, rows[:limit])`.
    """
    key = normalize_emu_key(prefix)
    if not key:
        return 0, []
    path = db_path or _db_path()
    if not path.exists():
        return 0, []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return 0, []
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='emu_archive'"
        ).fetchone()
        if not has_table:
            return 0, []
        like = f"{key}%"
        total = int(
            conn.execute("SELECT COUNT(*) FROM emu_archive WHERE emu_key LIKE ?", (like,)).fetchone()[0]
        )
        rows = conn.execute(
            "SELECT * FROM emu_archive WHERE emu_key LIKE ? ORDER BY emu_key LIMIT ?",
            (like, max(1, limit)),
        ).fetchall()
        return total, [_row_to_dict(r) for r in rows]
    except sqlite3.Error:
        return 0, []
    finally:
        conn.close()


def format_allocation(info: dict | None) -> str:
    """Format concise human-readable allocation string (e.g. '上海局 · 南京动车段 · 南京南所 · 长客')."""
    if not info:
        return ""
    parts: list[str] = []
    for k in ("bureau", "depot", "operation_depot", "formation", "manufacturer"):
        val = (info.get(k) or "").strip()
        if val and val not in parts and val != "未知":
            parts.append(val)
    return " · ".join(parts)
