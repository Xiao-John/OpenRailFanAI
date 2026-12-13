"""Shared photo dictionary schema and independent UTC data revisions."""
from contextlib import closing
import json
import sqlite3
from urllib.parse import urlsplit
from datetime import datetime, timezone, timedelta

TABLES = ('photo_spot_doc', 'photo_spot_seed', 'photo_spot_clean')
VERSION_KEY = 'photo_spots_version'
SCHEMA_KEY = 'photo_spots_schema_version'
SCHEMA = """
-- 机位线索文档库（由 scripts/build_photo_spots.py 维护）
-- 一行 = 一个"确实在讲某地点拍车"的网页；正文原文入库供生成层阅读，不做结构化点位抽取。
CREATE TABLE IF NOT EXISTS photo_spot_doc (
    url         TEXT PRIMARY KEY,
    domain      TEXT,
    title       TEXT,
    source      TEXT,              -- 来源标签（bilibili/sohu/zhihu…）
    scope       TEXT,              -- 该文档对应的地方（站名/线路名/城市）
    scope_kind  TEXT,              -- city / station / line
    entities    TEXT,              -- 命中并校验通过的具体铁路实体（JSON 数组）
    reasons     TEXT,              -- 判定依据（可复核；回答时用于标注来源可信度）
    content_hash TEXT,             -- 正文指纹（去重用：同一篇攻略常有多条 URL，如 B站 read/opus/mobile）
    page_text   TEXT,              -- 抓取到的正文原文（未抓到则为空，snippet 兜底）
    snippet     TEXT,              -- 搜索引擎摘要（正文抓取失败时的替代证据）
    fetch_ok    INTEGER NOT NULL DEFAULT 0,
    char_count  INTEGER NOT NULL DEFAULT 0,
    published   TEXT,
    fetched_at  TEXT NOT NULL
);

-- 已跑过的发现查询（让建库可续跑，并提供覆盖率口径）
CREATE TABLE IF NOT EXISTS photo_spot_seed (
    query      TEXT PRIMARY KEY,
    scope      TEXT,
    scope_kind TEXT,
    ok         INTEGER NOT NULL DEFAULT 0,
    found      INTEGER NOT NULL DEFAULT 0,   -- 通过三道闸门的文档数
    raw        INTEGER NOT NULL DEFAULT 0,    -- 引擎返回的原始结果数
    note       TEXT,
    ran_at     TEXT NOT NULL
);
"""
SCHEMA += "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);"
SCHEMA += """
-- 双模型交叉校验的结构化机位库（由 B站专栏纯文本 + MiMo/GLM 质检修复生成）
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
from app.data.photo_annotations import SCHEMA as ANNOTATION_SCHEMA
SCHEMA += '\n' + ANNOTATION_SCHEMA


def migrate(conn):
    # Caller creates SCHEMA first; do not executescript inside a transaction here.
    cols = {row[1] for row in conn.execute('PRAGMA table_info(photo_spot_doc)')}
    if cols and 'content_hash' not in cols:
        conn.execute('ALTER TABLE photo_spot_doc ADD COLUMN content_hash TEXT')
    for name, column in [('scope','scope'),('domain','domain'),('fetched','fetched_at'),('hash','content_hash')]:
        conn.execute(f'CREATE INDEX IF NOT EXISTS ix_psd_{name} ON photo_spot_doc({column})')


def utc(value):
    try:
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (ValueError, TypeError):
        return None


def revision(conn, meta):
    """Legacy row dates protect newer local data before its first version stamp."""
    values = []
    explicit = meta.get(VERSION_KEY)
    if explicit:
        parsed = utc(explicit)
        if not parsed:
            raise ValueError('invalid photo dictionary revision')
        values.append(parsed)
    for table, column in [('photo_spot_doc','fetched_at'),('photo_spot_seed','ran_at')]:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            for (value,) in conn.execute(f'SELECT DISTINCT {column} FROM {table}'):
                parsed = utc(value)
                if not parsed:
                    raise ValueError('invalid legacy photo timestamp')
                values.append(parsed)
    return max(values) if values else None


def stamp(conn):
    meta = dict(conn.execute('SELECT key,value FROM meta'))
    previous = revision(conn, meta)
    now = datetime.now(timezone.utc)
    if previous and now <= previous:
        now = previous + timedelta(microseconds=1)
    conn.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)',
                     [(VERSION_KEY,now.isoformat()),(SCHEMA_KEY,'1')])


def adopt(conn):
    """Attach metadata to an existing snapshot without claiming fresh collection."""
    meta = dict(conn.execute('SELECT key,value FROM meta'))
    value = revision(conn, meta)
    if value and VERSION_KEY not in meta:
        conn.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)',
                         [(VERSION_KEY,value.isoformat()),(SCHEMA_KEY,'1')])


def clean_table_exists(conn) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='photo_spot_clean'"
        ).fetchone()
    )


def _norm_key(raw: str) -> str:
    s = (raw or '').strip()
    for suf in ('火车站', '高铁站', '市', '站'):
        if len(s) > len(suf) and s.endswith(suf):
            return s[:-len(suf)]
    return s


def _jlist(val):
    try:
        v = json.loads(val or '[]')
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


def _clean_row(r) -> dict:
    return {
        'spot_id': r['spot_id'],
        'name': r['name'],
        'city': r['city'],
        'location_hint': r['location_hint'] or '',
        'stations': _jlist(r['stations_json']),
        'lines': _jlist(r['lines_json']),
        'subjects': _jlist(r['subjects_json']),
        'lighting': r['lighting'] or '',
        'focal_length': r['focal_length'] or '',
        'access_and_safety': r['access_and_safety'] or '',
        'status': r['status'] or 'uncertain',
        'confidence': r['confidence'] or 'L3_needs_review',
        'evidence': _jlist(r['evidence_json']),
        'url': r['url'] or '',
        'article_title': r['article_title'] or '',
        'pub_time': r['pub_time'] or '',
    }


def query_clean_spots(conn, keys: list[str], limit: int = 8) -> list[dict]:
    """Query structured dual-model-verified photo spots by city, station, line, or landmark."""
    if not keys or not clean_table_exists(conn):
        return []

    norm_keys = []
    for k in keys:
        k = (k or '').strip()
        if not k:
            continue
        if k not in norm_keys:
            norm_keys.append(k)
        nk = _norm_key(k)
        if nk and nk not in norm_keys:
            norm_keys.append(nk)
    if not norm_keys:
        return []

    conds, args = [], []
    for k in norm_keys:
        conds.append(
            "(city = ? OR name LIKE ? OR location_hint LIKE ? "
            "OR stations_json LIKE ? OR lines_json LIKE ? OR subjects_json LIKE ?)"
        )
        args.extend([k, f'%{k}%', f'%{k}%', f'%{k}%', f'%{k}%', f'%{k}%'])

    primary = norm_keys[-1] if len(norm_keys) > 1 and len(norm_keys[-1]) < len(norm_keys[0]) else norm_keys[0]
    sql = (
        f"SELECT * FROM photo_spot_clean WHERE {' OR '.join(conds)} "
        "ORDER BY "
        "  CASE WHEN name = ? THEN 0 "
        "       WHEN name LIKE ? THEN 1 "
        "       WHEN city = ? THEN 2 "
        "       WHEN stations_json LIKE ? OR lines_json LIKE ? THEN 3 "
        "       ELSE 4 END, "
        "  CASE WHEN confidence = 'L2_verified' THEN 0 ELSE 1 END, "
        "  CASE WHEN status = 'active' THEN 0 WHEN status = 'uncertain' THEN 1 ELSE 2 END, "
        "  pub_time DESC "
        "LIMIT ?"
    )
    rows = conn.execute(
        sql,
        (*args, primary, f'%{primary}%', primary, f'%{primary}%', f'%{primary}%', max(1, limit) * 3),
    ).fetchall()

    out = []
    seen_name: set[tuple[str, str]] = set()
    for r in rows:
        dedup_key = (str(r['city'] or '').strip(), str(r['name'] or '').strip())
        if dedup_key in seen_name:
            continue
        seen_name.add(dedup_key)

        out.append(_clean_row(r))
        if len(out) >= limit:
            break
    return out


def _station_key(value: str) -> str:
    # Keep administrative suffixes and direction words. 上海, 上海南, 上海虹桥
    # are different stations. A connector may supply the generic 站 suffix.
    return value.strip().removesuffix("站")


def _article_url(value: str) -> str:
    try:
        url = urlsplit(value)
    except (ValueError, TypeError):
        return ""
    return value if url.scheme in ("https", "http") and url.hostname and url.username is None else ""


def _spots_by_station(conn, stations: list[str], lines: list[str], limit: int) -> dict:
    order, aliases = {}, {}
    for index, station in enumerate(stations):
        order.setdefault(station, (index, station))
        key = _station_key(station)
        if key:
            aliases.setdefault(key, (index, station))
    route_lines = set(lines)
    # One bounded scan of the small offline catalogue avoids SQLite parameter
    # limits on long routes and prevents substring hits or cross-city matches.
    candidates = []
    # Conflicting reports about the same named place are common. Do not
    # recommend it based on an older or less precise "active" duplicate.
    closed = {(str(city or "").strip(), str(name or "").strip()) for city, name in conn.execute(
        "SELECT city,name FROM photo_spot_clean WHERE status='fenced_or_closed'")}
    excluded = set()
    for row in conn.execute("SELECT * FROM photo_spot_clean ORDER BY pub_time DESC, spot_id"):
        matches = []
        for name in _jlist(row["stations_json"]):
            if isinstance(name, str):
                match = order.get(name.strip()) or aliases.get(_station_key(name))
                if match:
                    matches.append(match)
        if not matches:
            continue
        identity = (str(row["city"] or "").strip(), str(row["name"] or "").strip())
        if identity in closed:
            excluded.add(identity)
            continue
        if not identity[1]:
            continue
        index, station = min(matches)
        line = next((s for s in _jlist(row["lines_json"]) if isinstance(s, str) and s in route_lines), None)
        # Publication time breaks ties after confidence and line evidence.
        score = (index, row["confidence"] != "L2_verified", not line, row["status"] != "active")
        candidates.append((score, identity, station, line, row))

    seen = set()
    items = []
    for (index, *_), identity, station, line, row in sorted(candidates, key=lambda item: item[0]):
        if identity in seen:
            continue
        seen.add(identity)
        if len(items) >= limit:
            continue
        item = _clean_row(row)
        item.pop("evidence", None)
        item.update(matched_station=station, station_index=index, matched_line=line,
                    url=_article_url(item["url"]), cleaned_at=row["cleaned_at"])
        items.append(item)
    return {"status": "success" if items else "empty", "items": items, "total": len(seen),
            "shown": len(items), "truncated": len(seen) > len(items), "excluded_closed": len(excluded),
            "message": "按原文关联车站排列，实际位置和开放情况请以现场为准。" if items
            else "当前机位库没有与沿途车站匹配的可展示记录。"}


def route_spots(stations: list[str], lines: list[str], limit: int = 24, *, db_path=None) -> dict:
    from app.data import dict as dictionary
    try:
        path = (db_path or dictionary.db_path()).resolve()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            if clean_table_exists(conn):
                return _spots_by_station(conn, stations, lines, limit)
    except (sqlite3.Error, OSError, IndexError):
        # Some older dictionary packages contain only a subset of the columns.
        pass
    return {"status": "failed", "items": [], "message": "本地机位资料暂不可用，请检查离线词典。"}
