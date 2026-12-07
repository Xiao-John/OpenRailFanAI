#!/usr/bin/env python3
"""Extract the official train-number alias table from either:
  1. patrickxuu/12306-train-number-mapping JSON (`data/12306_train_number_mapping.json`)
  2. A locally downloaded 12306 `trainPrefix.<hash>.js` bundle
"""
import argparse
import hashlib
import json
import re
import tempfile
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / "backend/app/rail_code/snapshots/aliases.json"
OFFICIAL_ASSET = re.compile(r"trainPrefix\.[a-f0-9]+\.js")
OLD = re.compile(r"(?:[KTZ][1-9][0-9]{0,3}|[1-9][0-9]{3})")
NEW = re.compile(r"[ZNVY][1-9][0-9]{0,3}")
STATION = re.compile(r"[\u3400-\u9fff·]{1,30}")


def _validate_rows(raw_rows: list[list[str]]) -> list[list[str]]:
    if any(
        not isinstance(row, list)
        or len(row) != 4
        or not all(isinstance(field, str) for field in row)
        or not all(pattern.fullmatch(field) for pattern, field in zip((OLD, STATION, STATION, NEW), row))
        or row[1] == row[2]
        for row in raw_rows
    ):
        raise ValueError("官方候选表包含未审阅的字段格式")
    rows = sorted(set(map(tuple, raw_rows)))
    required = {
        ("K285", "北京", "烟台", "V25"),
        ("T109", "北京", "上海", "N3"),
        ("1461", "北京", "上海", "V6061"),
    }
    if not required.issubset(rows):
        raise ValueError("缺少第一阶段基准样本")
    return [list(row) for row in rows]


def extract(raw: bytes) -> list[list[str]]:
    if len(raw) > 2_000_000:
        raise ValueError("页面资源过大")
    source = raw.decode("utf-8")
    tables = []
    for match in re.finditer(r"\be\.exports=\s*(?=\[\[)", source):
        rows, _ = json.JSONDecoder().raw_decode(source, match.end())
        if len(rows) < 100:
            continue
        tables.append(_validate_rows(rows))
    if len(tables) != 1:
        raise ValueError("未能唯一识别官方对照表")
    return tables[0]


def extract_mapping_json(raw: bytes) -> tuple[list[list[str]], dict]:
    """Import from patrickxuu/12306-train-number-mapping `12306_train_number_mapping.json`."""
    payload = json.loads(raw.decode("utf-8"))
    meta = payload.get("metadata") or {}
    records = payload.get("data")
    if not isinstance(records, list) or len(records) < 100:
        raise ValueError("mapping JSON 缺少有效 data 数组")
    raw_rows = [
        [str(r["old_train"]).strip(), str(r["origin"]).strip(), str(r["destination"]).strip(), str(r["new_train"]).strip()]
        for r in records
    ]
    rows = _validate_rows(raw_rows)
    script_url = str(meta.get("source_script") or "")
    asset_name = script_url.rsplit("/", 1)[-1] if "/" in script_url else "12306_train_number_mapping.json"
    info = {
        "asset": asset_name,
        "sha256": str(meta.get("source_script_sha256") or hashlib.sha256(raw).hexdigest()),
        "source_repo": "https://github.com/patrickxuu/12306-train-number-mapping",
        "retrieved_at": str(meta.get("retrieved_at") or ""),
    }
    return rows, info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="Path to trainPrefix.<hash>.js or 12306_train_number_mapping.json")
    parser.add_argument("--asset-name", default="", help="Original trainPrefix.<hash>.js name (required for JS bundle)")
    parser.add_argument("--mapping-json", action="store_true", help="Input is patrickxuu/12306-train-number-mapping JSON")
    parser.add_argument("--output", type=Path, default=DESTINATION)
    args = parser.parse_args()
    raw = args.bundle.read_bytes()
    if args.mapping_json or args.bundle.suffix.lower() == ".json":
        rows, info = extract_mapping_json(raw)
        snapshot = {
            "effective_origin_date": "2026-11-25",
            "asset": info["asset"],
            "sha256": info["sha256"],
            "source_repo": info["source_repo"],
            "retrieved_at": info["retrieved_at"],
            "rows": rows,
        }
    else:
        if not OFFICIAL_ASSET.fullmatch(args.asset_name):
            parser.error("需要原始 trainPrefix.<hash>.js 资源名")
        rows = extract(raw)
        snapshot = {
            "effective_origin_date": "2026-11-25",
            "asset": args.asset_name,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "rows": rows,
        }
    # The source is data only. Never import or execute its JavaScript.
    header = {key: value for key, value in snapshot.items() if key != "rows"}
    prefix = json.dumps(header, ensure_ascii=False, indent=2).removesuffix("\n}")
    lines = [json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows]
    serialized = prefix + ',\n  "rows": [\n    ' + ",\n    ".join(lines) + "\n  ]\n}\n"
    # Readers see either the previous complete snapshot or this complete one.
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=args.output.parent,
                                     prefix='.rail-aliases-', delete=False) as temporary:
        temporary_path = Path(temporary.name)
        temporary.write(serialized)
        temporary.flush()
        os.fsync(temporary.fileno())
    try:
        temporary_path.replace(args.output)
    finally:
        temporary_path.unlink(missing_ok=True)
    print(f"{len(rows)} 条官方记录，{sum(row[0] != row[3] for row in rows)} 条实际改号")


if __name__ == "__main__":
    main()
