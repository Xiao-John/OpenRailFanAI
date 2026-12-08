#!/usr/bin/env python3
"""Import LLM-cleaned Bilibili photo spots + raw articles into OpenRailFanAI's `dict.db`.

Writes:
  1. `photo_spot_doc`: inserts newly crawled Bilibili plain-text articles (preserving existing rows).
  2. `photo_spot_clean`: structured, evidence-verified spot records (`L2_verified` / `L3_needs_review`).

Usage:
    python3 scripts/import_cleaned_spots.py \\
        --cleaned data/bili_spots_cleaned.jsonl \\
        --raw data/bili_articles.jsonl \\
        --dict-db backend/data/dict.db
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

CLEAN_SCHEMA = """
CREATE TABLE IF NOT EXISTS photo_spot_clean (
    spot_id           TEXT PRIMARY KEY,
    url               TEXT NOT NULL,
    cv_id             INTEGER,
    article_title     TEXT,
    pub_time          TEXT,
    name              TEXT NOT NULL,
    city              TEXT NOT NULL,
    location_hint     TEXT,
    stations_json     TEXT NOT NULL,
    lines_json        TEXT NOT NULL,
    subjects_json     TEXT NOT NULL,
    lighting          TEXT,
    focal_length      TEXT,
    access_and_safety TEXT,
    status            TEXT NOT NULL,
    confidence        TEXT NOT NULL,
    evidence_json     TEXT NOT NULL,
    cleaned_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_photo_spot_clean_city ON photo_spot_clean(city);
CREATE INDEX IF NOT EXISTS ix_photo_spot_clean_conf ON photo_spot_clean(confidence);
"""


def _spot_id(url: str, name: str, city: str) -> str:
    raw = f"{url}|{city}|{name}".encode("utf-8")
    return "psc_" + hashlib.sha256(raw).hexdigest()[:20]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cleaned", required=True, help="Path to bili_spots_cleaned.jsonl")
    parser.add_argument("--raw", default="", help="Optional path to bili_articles.jsonl (also updates photo_spot_doc)")
    parser.add_argument("--dict-db", default="backend/data/dict.db", help="Target dict.db path")
    parser.add_argument(
        "--min-confidence",
        choices=("L2_verified", "L3_needs_review"),
        default="L3_needs_review",
        help="Minimum confidence tier to import (default: L3_needs_review; skips L4_unverified)",
    )
    args = parser.parse_args()

    cleaned_path = Path(args.cleaned)
    db_path = Path(args.dict_db)
    if not cleaned_path.exists():
        print(f"ERROR: cleaned JSONL not found: {cleaned_path}", file=sys.stderr)
        sys.exit(1)
    if not db_path.exists():
        print(f"ERROR: dict.db not found: {db_path}", file=sys.stderr)
        sys.exit(1)

    allowed_tiers = {"L2_verified"} if args.min_confidence == "L2_verified" else {"L2_verified", "L3_needs_review"}
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    conn = sqlite3.connect(str(db_path))
    conn.executescript(CLEAN_SCHEMA)

    # Pre-scan cleaned JSONL to know which URLs actually contain photo spots
    spot_urls: set[str] = set()
    with cleaned_path.open("r", encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            try:
                art = json.loads(ln)
            except Exception:
                continue
            if art.get("is_spot_article") and art.get("url"):
                spot_urls.add(str(art["url"]))

    # 1. Optional: import ONLY spot-bearing raw Bilibili articles into photo_spot_doc
    doc_inserted = 0
    if args.raw and Path(args.raw).exists():
        raw_rows = []
        with Path(args.raw).open("r", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    obj = json.loads(ln)
                except Exception:
                    continue
                if not obj.get("fetch_ok") or not obj.get("url") or not obj.get("text"):
                    continue
                if str(obj["url"]) not in spot_urls:
                    continue
                text = str(obj["text"])
                chash = hashlib.sha1(text.encode("utf-8")).hexdigest()
                raw_rows.append(
                    (
                        obj["url"],
                        "bilibili",
                        str(obj.get("title") or ""),
                        "bilibili",
                        str(obj.get("scope") or "全国"),
                        "city",
                        "[]",
                        json.dumps(["B站专栏采集（纯文本）"], ensure_ascii=False),
                        chash,
                        text,
                        text[:300],
                        1,
                        len(text),
                        str(obj.get("pub_time") or ""),
                        str(obj.get("fetched_at") or now_iso),
                    )
                )
        with conn:
            cur = conn.executemany(
                "INSERT OR IGNORE INTO photo_spot_doc("
                "url, domain, title, source, scope, scope_kind, entities, reasons, "
                "content_hash, page_text, snippet, fetch_ok, char_count, published, fetched_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                raw_rows,
            )
            doc_inserted = cur.rowcount

    # 2. Import cleaned structured spots into photo_spot_clean
    spot_rows = []
    skipped_unverified = 0
    with cleaned_path.open("r", encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            try:
                art = json.loads(ln)
            except Exception:
                continue
            if not art.get("is_spot_article"):
                continue
            url = str(art.get("url") or "")
            for sp in art.get("spots") or []:
                conf = str(sp.get("confidence") or "L4_unverified")
                if conf not in allowed_tiers:
                    skipped_unverified += 1
                    continue
                name = str(sp.get("name") or "").strip()
                city = str(sp.get("city") or art.get("scope") or "").strip()
                if not name or not city:
                    continue
                sid = _spot_id(url, name, city)
                spot_rows.append(
                    (
                        sid,
                        url,
                        art.get("cv_id"),
                        str(art.get("title") or ""),
                        str(art.get("pub_time") or ""),
                        name,
                        city,
                        str(sp.get("location_hint") or ""),
                        json.dumps(sp.get("verified_stations") or sp.get("stations") or [], ensure_ascii=False),
                        json.dumps(sp.get("verified_lines") or sp.get("lines") or [], ensure_ascii=False),
                        json.dumps(sp.get("subjects") or [], ensure_ascii=False),
                        str(sp.get("lighting") or ""),
                        str(sp.get("focal_length") or ""),
                        str(sp.get("access_and_safety") or ""),
                        str(sp.get("status") or "uncertain"),
                        conf,
                        json.dumps(sp.get("verified_evidence") or [], ensure_ascii=False),
                        str(art.get("cleaned_at") or now_iso),
                    )
                )

    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO photo_spot_clean VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            spot_rows,
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            ("photo_spot_clean_imported_at", now_iso),
        )
        total_clean = conn.execute("SELECT COUNT(*) FROM photo_spot_clean").fetchone()[0]

    conn.close()
    print(
        f"Imported {len(spot_rows):,} cleaned spots (skipped {skipped_unverified} unverified) | "
        f"photo_spot_clean total={total_clean:,} | photo_spot_doc +{doc_inserted}"
    )


if __name__ == "__main__":
    main()
