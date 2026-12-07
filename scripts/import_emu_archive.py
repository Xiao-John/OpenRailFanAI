#!/usr/bin/env python3
"""Import EMU fleet allocation archive (4,686+ trainsets) and national railway
station profiles (9,566+ stations) from zengliang141/EMU-Archive (`prisma/data/emu.db`)
into OpenRailFanAI's `dict.db`.

Usage:
    python3 scripts/import_emu_archive.py /path/to/EMU-Archive/prisma/data/emu.db backend/data/dict.db
"""
from __future__ import annotations

import datetime
import json
import re
import sqlite3
import sys
from pathlib import Path

_NON_ALNUM_RE = re.compile(r"[^0-9A-Za-z]+")


def normalize_emu_key(raw: str) -> str:
    return _NON_ALNUM_RE.sub("", (raw or "").strip()).upper()


def main() -> None:
    if len(sys.argv) < 3:
        print("Usage: import_emu_archive.py <emu.db> <dict.db>")
        sys.exit(1)

    src_path = Path(sys.argv[1])
    dst_path = Path(sys.argv[2])
    if not src_path.exists():
        print(f"ERROR: source emu.db not found: {src_path}")
        sys.exit(1)
    if not dst_path.exists():
        print(f"ERROR: target dict.db not found: {dst_path}")
        sys.exit(1)

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row

    # 1. Extract flattened EMU fleet records
    emu_query = """
        SELECT
            t.id,
            t.trainsetNumber,
            t.displayName,
            t.subModel,
            t.formation,
            t.status,
            t.remark,
            m.name AS model_name,
            m.series AS model_series,
            m.family AS model_family,
            mf.shortName AS mfr_short,
            mf.name AS mfr_name,
            rb.name AS bureau_name,
            d.name AS depot_name,
            od.name AS op_depot_name
        FROM trainsets t
        LEFT JOIN models m ON t.modelId = m.id
        LEFT JOIN manufacturers mf ON t.manufacturerId = mf.id
        LEFT JOIN allocations a ON a.id = (
            SELECT a2.id FROM allocations a2
            WHERE a2.trainsetId = t.id
            ORDER BY a2.isCurrent DESC, a2.id DESC
            LIMIT 1
        )
        LEFT JOIN railway_bureaus rb ON a.railwayBureauId = rb.id
        LEFT JOIN depots d ON a.depotId = d.id
        LEFT JOIN operation_depots od ON a.operationDepotId = od.id
    """

    emu_rows: dict[str, tuple] = {}
    for r in src.execute(emu_query):
        display = (r["displayName"] or "").strip()
        if not display:
            model = (r["model_name"] or "").strip()
            tno = (r["trainsetNumber"] or "").strip()
            display = f"{model}-{tno}" if model and tno else (tno or model)
        key = normalize_emu_key(display)
        if not key:
            continue
        mfr = (r["mfr_short"] or r["mfr_name"] or "").strip()
        emu_rows[key] = (
            key,
            display,
            (r["trainsetNumber"] or "").strip() or None,
            (r["model_name"] or "").strip() or None,
            (r["subModel"] or "").strip() or None,
            (r["model_series"] or "").strip() or None,
            (r["model_family"] or "").strip() or None,
            mfr or None,
            (r["formation"] or "").strip() or None,
            (r["bureau_name"] or "").strip() or None,
            (r["depot_name"] or "").strip() or None,
            (r["op_depot_name"] or "").strip() or None,
            (r["status"] or "").strip() or None,
            (r["remark"] or "").strip() or None,
            now_iso,
        )

    # 2. Extract national station profiles (`rail_stations`)
    station_rows: list[tuple] = []
    telecode_by_name: dict[str, str] = {}
    for r in src.execute(
        "SELECT name, rawName, pinyin, telecode, tmis, province, bureau, category FROM rail_stations"
    ):
        name = (r["name"] or "").strip()
        if not name:
            continue
        tc = (r["telecode"] or "").strip().upper() or None
        if tc and len(tc) == 3 and tc.isalpha():
            telecode_by_name[name] = tc
        raw_meta = json.dumps(
            {
                "source": "EMU-Archive",
                "raw_name": r["rawName"],
                "category": r["category"],
            },
            ensure_ascii=False,
        )
        station_rows.append(
            (
                name,
                (r["pinyin"] or "").strip() or None,
                tc,
                (r["tmis"] or "").strip() or None,
                (r["bureau"] or "").strip() or None,
                None,
                (r["province"] or "").strip() or None,
                None,
                None,
                raw_meta,
                now_iso,
            )
        )

    src.close()

    # 3. Write into dict.db
    dst = sqlite3.connect(str(dst_path))
    dst.executescript(
        """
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
    )

    with dst:
        dst.execute("DELETE FROM emu_archive")
        dst.executemany(
            "INSERT OR REPLACE INTO emu_archive VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            list(emu_rows.values()),
        )

        # Preserve any existing non-EMU-Archive jprailfan station_profile rows
        dst.executemany(
            "INSERT OR IGNORE INTO station_profile("
            "station, pinyin, telecode, tmjs_no, bureau, is_settlement, "
            "region, restriction, phone_area, raw_json, fetched_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            station_rows,
        )

        # Backfill telecodes into rail_graph_node & line_station where missing
        backfilled_graph = 0
        if dst.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rail_graph_node'"
        ).fetchone():
            pairs = [
                (tc, st)
                for st, tc in telecode_by_name.items()
            ]
            cur = dst.executemany(
                "UPDATE rail_graph_node SET telecode = ? WHERE station = ? AND (telecode IS NULL OR telecode = '')",
                pairs,
            )
            backfilled_graph = cur.rowcount

        backfilled_ls = 0
        if dst.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_station'"
        ).fetchone():
            pairs = [(tc, st) for st, tc in telecode_by_name.items()]
            cur = dst.executemany(
                "UPDATE line_station SET telecode = ? WHERE station = ? AND (telecode IS NULL OR telecode = '')",
                pairs,
            )
            backfilled_ls = cur.rowcount

        dst.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            ("emu_archive_imported_at", now_iso),
        )
        dst.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            ("emu_archive_source", "https://github.com/zengliang141/EMU-Archive"),
        )

        st_total = dst.execute("SELECT COUNT(*) FROM station_profile").fetchone()[0]

    dst.execute("VACUUM")
    dst.close()
    print(
        f"Imported {len(emu_rows):,} EMU trainsets, station_profile total={st_total:,}, "
        f"backfilled telecodes (rail_graph_node={backfilled_graph:,}, line_station={backfilled_ls:,})"
    )
    print(f"Final dict.db size: {dst_path.stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
