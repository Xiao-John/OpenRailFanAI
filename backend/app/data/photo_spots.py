"""Shared photo dictionary schema and independent UTC data revisions."""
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


def query_clean_spots(conn, keys: list[str], limit: int = 8) -> list[dict]:
    """Query structured dual-model-verified photo spots by city, station, line, or landmark."""
    import json as _json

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

        def _jlist(val):
            try:
                v = _json.loads(val or '[]')
                return v if isinstance(v, list) else []
            except (ValueError, TypeError):
                return []

        out.append({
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
        })
        if len(out) >= limit:
            break
    return out
