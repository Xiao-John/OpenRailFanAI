"""Build immutable release artifacts from a committed SQLite backup."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

from app.updates import dictionary, data_pack, datasets, service_calendar

GROUPS = {
    'gtfs': (dictionary.GTFS_TABLES + service_calendar.TABLES, ('gtfs_tag','gtfs_pulled_at')),
    'rail_graph': (('rail_graph_node','rail_graph_edge'), ('osm_rail_graph_built_at','osm_rail_graph_source')),
    'emu_archive': (('emu_archive','station_profile'), ('emu_archive_imported_at','emu_archive_source')),
    'lines': (('line_master','line_station'), ('lines_pulled_at',)),
    'photo_spots': (('photo_spot_doc','photo_spot_seed','photo_spot_clean','photo_annotation_doc','photo_annotation_issue'), ('photo_spots_version','photo_spot_clean_imported_at','photo_spots_schema_version')),
    'rail_lore': (('rail_lore',), ('rail_lore_updated_at','rail_lore_qa_at')),
    'stations': (('station_lookup',), ('station_lookup_sha256','station_lookup_pulled_at')),
    'rail_code': (('rail_code_snapshot',), ()),
}


def digest_file(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(256*1024),b''):
            h.update(chunk)
    return h.hexdigest()


def build(source, directory, version):
    if not data_pack.pack_tag_key(version):
        raise ValueError('数据包版本须为 data-YYYYMMDD[-N]')
    source, directory = Path(source).resolve(), Path(directory).resolve()
    directory.parent.mkdir(parents=True,exist_ok=True)
    if directory.exists():
        raise ValueError('数据包输出目录已存在，请使用新的版本目录')
    with tempfile.TemporaryDirectory(prefix='.pack-',dir=directory.parent) as temporary:
        staging=Path(temporary)
        snapshot=staging/'dict.db'
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as origin, closing(sqlite3.connect(snapshot)) as conn:
            origin.backup(conn)
            dictionary._validate(conn)
            meta=dict(conn.execute('SELECT key,value FROM meta'))
            if not dictionary.tag_key(meta.get('gtfs_tag')):
                raise ValueError('快照缺少有效GTFS版本')
            # Catch missing, empty or disconnected references before publishing
            # an immutable release that clients would refuse at install time.
            datasets.plan(conn, conn, meta, {})
            for table in ('data_install_receipt','data_row_source'):
                conn.execute('DROP TABLE IF EXISTS '+table)
            conn.execute("DELETE FROM meta WHERE key='data_generation'")
            conn.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('data_pack_version',version))
            conn.commit()
            present={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            groups={}
            for name,(tables,keys) in GROUPS.items():
                selected=[t for t in tables if t in present]
                counts={t:conn.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in selected}
                groups[name]={'metadata':{k:meta[k] for k in keys if k in meta},'counts':counts}
                fingerprints={}
                for table in selected:
                    columns=[r[1] for r in conn.execute('PRAGMA table_info('+table+')')]
                    h=hashlib.sha256()
                    for row in conn.execute('SELECT * FROM '+table+' ORDER BY '+','.join('"'+c+'"' for c in columns)):
                        h.update(json.dumps(row,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode());h.update(b'\n')
                    fingerprints[table]=h.hexdigest()
                groups[name]['table_sha256']=fingerprints
        archive=staging/'dict.db.gz'
        with snapshot.open('rb') as src,archive.open('wb') as raw,gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as dst:
            for chunk in iter(lambda:src.read(256*1024),b''):
                dst.write(chunk)
        digest=digest_file(archive)
        manifest={'schema_version':1,'version':version,'built_at':datetime.now(timezone.utc).isoformat(),
                  'asset':{'name':archive.name,'size_bytes':archive.stat().st_size,'sha256':digest},'datasets':groups}
        (staging/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
        (staging/'dict.db.gz.sha256').write_text(digest+'  dict.db.gz\n')
        snapshot.unlink()
        staging.rename(directory)
    return manifest


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path);parser.add_argument('output',type=Path);parser.add_argument('version')
    args=parser.parse_args()
    print(json.dumps(build(args.source,args.output,args.version),ensure_ascii=False,indent=2))
