"""Additional public datasets merged under the dictionary's SQLite write transaction."""
from datetime import datetime, timezone
import json
import re
import sys
import uuid

from app.updates.github import UpdateError

SCHEMA = '''
CREATE TABLE IF NOT EXISTS data_install_receipt (
 job_id TEXT PRIMARY KEY, dataset TEXT NOT NULL, version TEXT NOT NULL,
 installed_at TEXT NOT NULL, generation TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS data_row_source (
 table_name TEXT NOT NULL, row_key TEXT NOT NULL, source TEXT NOT NULL,
 PRIMARY KEY(table_name,row_key)
);
CREATE TABLE IF NOT EXISTS station_lookup (
 name TEXT PRIMARY KEY, code TEXT NOT NULL UNIQUE, pinyin TEXT NOT NULL,
 py_short TEXT NOT NULL, num INTEGER NOT NULL, city TEXT NOT NULL
);
'''


def stamp(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None:
            raise ValueError()
        return result.astimezone(timezone.utc)
    except (ValueError, AttributeError, OverflowError):
        raise UpdateError('version', '数据集版本时间无效') from None


def newer(incoming, existing, key):
    new = stamp(incoming.get(key))
    if new is None:
        return False
    old = stamp(existing.get(key))
    return old is None or new > old


MIN_STATIONS = 1000
MAX_STATIONS = 50000


def validate_station_rows(rows):
    """Use the same record and size constraints for direct and packaged feeds."""
    names, codes = set(), set()
    for name, code, pinyin, short, num, city in rows:
        if (not all(isinstance(field, str) for field in (name, code, pinyin, short, city))
                or not name.strip() or len(name) > 100 or not re.fullmatch('[A-Z]{3}', code)
                or not pinyin.isascii() or not pinyin.isalpha()
                or not short.isascii() or not short.isalpha()
                or type(num) is not int or not 0 <= num < 2**63
                or name in names or code in codes):
            raise UpdateError('feed', '站名表记录或唯一性无效')
        names.add(name)
        codes.add(code)
        if len(names) > MAX_STATIONS:
            raise UpdateError('empty_feed', '站名表记录数异常')
    if len(names) < MIN_STATIONS:
        raise UpdateError('empty_feed', '站名表记录数异常')
    return len(names)


def _station_table_changed(source, conn, incoming, existing):
    digest = incoming.get('station_lookup_sha256')
    if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise UpdateError('version', '站名表缺少有效的内容版本')
    columns = ('name', 'code', 'pinyin', 'py_short', 'num', 'city')
    if not set(columns) <= {r[1] for r in source.execute('PRAGMA table_info(station_lookup)')}:
        raise UpdateError('schema', '站名表缺少必要数据列')
    query = 'SELECT ' + ','.join(columns) + ' FROM station_lookup ORDER BY name'
    count = validate_station_rows(source.execute(query))
    if digest != existing.get('station_lookup_sha256'):
        return True
    installed = conn.execute('SELECT COUNT(*) FROM station_lookup').fetchone()[0]
    if not MIN_STATIONS <= installed <= MAX_STATIONS:
        return True
    # The digest identifies the original JS, which the pack does not contain.
    # An identical digest must describe the same records at both ends.
    if installed != count or any(tuple(a) != tuple(b) for a, b in zip(source.execute(query), conn.execute(query))):
        raise UpdateError('version', '同一版本的站名表内容冲突')
    return False


def plan(source, conn, incoming, existing):
    """Return full-table replacements; mixed-source detail tables merge separately."""
    present = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    tables, meta = [], []
    groups = [
        ('osm_rail_graph_built_at', ('rail_graph_node', 'rail_graph_edge'), ('osm_rail_graph_source',)),
        ('emu_archive_imported_at', ('emu_archive',), ('emu_archive_source',)),
        ('photo_spot_clean_imported_at', ('photo_spot_clean',), ()),
        ('rail_lore_updated_at', ('rail_lore',), ('rail_lore_qa_at',)),
        ('station_lookup_pulled_at', ('station_lookup',), ('station_lookup_sha256',)),
    ]
    for key, names, extras in groups:
        if newer(incoming, existing, key):
            if not set(names) <= present:
                raise UpdateError('schema', '数据集缺少必要数据表')
            # A time stamp alone must not let a half-built snapshot erase a
            # working national dataset. Photo revisions can explicitly delete rows.
            if key in ('osm_rail_graph_built_at', 'emu_archive_imported_at'):
                for table in names:
                    if not source.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone():
                        raise UpdateError('empty_feed', '数据包中的轨网或车组数据集为空')
            if key == 'osm_rail_graph_built_at':
                if source.execute("""
                    SELECT 1 FROM rail_graph_edge e
                    LEFT JOIN rail_graph_node a ON a.node_id=e.u
                    LEFT JOIN rail_graph_node b ON b.node_id=e.v
                    WHERE a.node_id IS NULL OR b.node_id IS NULL
                       OR typeof(e.dist_km) NOT IN ('integer','real')
                       OR e.dist_km<=0 OR e.dist_km>? LIMIT 1
                """, (sys.float_info.max,)).fetchone():
                    raise UpdateError('references', '轨网包含无效端点或里程')
                if not source.execute("SELECT 1 FROM rail_graph_node WHERE trim(station)<>'' LIMIT 1").fetchone():
                    raise UpdateError('empty_feed', '轨网缺少车站节点')
            if key == 'station_lookup_pulled_at' and not _station_table_changed(source, conn, incoming, existing):
                meta.append((key, incoming[key]))
                continue
            tables.extend(names)
            meta.extend((k, incoming[k]) for k in (key, *extras) if k in incoming)
    return tables, meta


def merge_details(source, conn, incoming, existing):
    """Preserve unowned/local rows; update rows imported by this same source."""
    present = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    changed = []
    if newer(incoming, existing, 'emu_archive_imported_at') and 'station_profile' in present:
        columns = [r[1] for r in conn.execute('PRAGMA table_info(station_profile)')]
        source_cols = {r[1] for r in source.execute('PRAGMA table_info(station_profile)')}
        if not set(columns) <= source_cols:
            raise UpdateError('schema', '车站档案缺少必要数据列')
        for row in source.execute('SELECT '+','.join(columns)+' FROM station_profile'):
            name = row[columns.index('station')]
            owner = conn.execute("SELECT source FROM data_row_source WHERE table_name='station_profile' AND row_key=?", (name,)).fetchone()
            exists = conn.execute('SELECT raw_json FROM station_profile WHERE station=?', (name,)).fetchone()
            raw = row[columns.index('raw_json')]
            def origin(value):
                try:
                    return 'emu_archive' if json.loads(value or '{}').get('source')=='EMU-Archive' else None
                except (ValueError,AttributeError):
                    return None
            source_name=origin(raw) or 'bundle'
            old_owner=owner[0] if owner else origin(exists[0]) if exists else None
            if exists and old_owner != source_name:
                continue
            conn.execute('INSERT OR REPLACE INTO station_profile('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')', row)
            conn.execute("INSERT OR REPLACE INTO data_row_source VALUES('station_profile',?,?)", (name,source_name))
        changed.append('station_profile')
    if newer(incoming, existing, 'osm_rail_graph_built_at') and 'line_station' in present:
        cols = [r[1] for r in conn.execute('PRAGMA table_info(line_station)')]
        if not set(cols) <= {r[1] for r in source.execute('PRAGMA table_info(line_station)')}:
            raise UpdateError('schema', '线路站序缺少必要数据列')
        # A community-sourced line owns its complete sequence.
        if source.execute("SELECT 1 FROM line_station WHERE region='osm' LIMIT 1").fetchone():
            conn.execute("DELETE FROM line_station WHERE region='osm'")
        for row in source.execute('SELECT '+','.join(cols)+" FROM line_station WHERE region='osm'"):
            line = row[cols.index('line')]
            if conn.execute("SELECT 1 FROM line_station WHERE line=? AND (region IS NULL OR region!='osm') LIMIT 1", (line,)).fetchone():
                continue
            conn.execute('INSERT INTO line_station('+','.join(cols)+') VALUES('+','.join('?' for _ in cols)+')', row)
        # On a fresh installation also bring over cached community line sequences.
        remote_lines={r[0] for r in source.execute("SELECT DISTINCT line FROM line_station WHERE region IS NULL OR region!='osm'")}
        for line in remote_lines:
            if conn.execute('SELECT 1 FROM line_station WHERE line=? LIMIT 1',(line,)).fetchone():
                continue
            conn.executemany('INSERT INTO line_station('+','.join(cols)+') VALUES('+','.join('?' for _ in cols)+')',
                             source.execute('SELECT '+','.join(cols)+' FROM line_station WHERE line=?',(line,)))
        changed.append('line_station')
    return changed


def receipt(conn, job_id, dataset, version, *, changed=True):
    old=conn.execute("SELECT value FROM meta WHERE key='data_generation'").fetchone()
    generation = uuid.uuid4().hex if changed or not old else old[0]
    conn.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', ('data_generation', generation))
    if job_id:
        conn.execute('INSERT OR REPLACE INTO data_install_receipt VALUES(?,?,?,?,?)',
                     (job_id, dataset, version, datetime.now(timezone.utc).isoformat(), generation))
    return generation


def installed_receipt(path, job_id):
    import sqlite3
    from contextlib import closing
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='data_install_receipt'").fetchone():
            return None
        row = conn.execute('SELECT dataset,version,generation FROM data_install_receipt WHERE job_id=?', (job_id,)).fetchone()
        return dict(zip(('dataset', 'version', 'generation'), row)) if row else None
