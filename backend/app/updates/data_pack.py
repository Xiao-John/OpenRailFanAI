"""Full offline database pack (`dict.db.gz`) updates, decoupled from App version releases.

Release convention on `Xiao-John/OpenRailFanAI`:
  - Software releases use semver tags (`v2.0.1`, `v2.1.0`) — read by `software.py`.
  - Database pack releases use `data-YYYYMMDD` (or `data-YYYYMMDD-N`) tags containing
    `dict.db.gz` — read exclusively by this module, so database updates never require
    rebuilding or reinstalling the APK/IPA, and never trigger false software updates.
"""
from __future__ import annotations

from contextlib import closing
import gzip
from pathlib import Path
import re
import sqlite3
import tempfile

from app.updates import dictionary, github

ASSET_NAME = "dict.db.gz"
MAX_COMPRESSED_BYTES = 128 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 256 * 1024 * 1024
VERSION_KEY = "data_pack_version"

_COUNT_TABLES = (
    "g_stop",
    "rail_graph_node",
    "line_station",
    "emu_archive",
    "station_profile",
    "photo_spot_clean",
    "rail_lore",
)


def pack_tag_key(tag: str | None) -> tuple[int, int] | None:
    m = re.fullmatch(r"data-(\d{8})(?:-(\d{1,6}))?", str(tag or "").strip())
    if not m:
        return None
    from datetime import datetime
    try:
        datetime.strptime(m.group(1), '%Y%m%d')
    except ValueError:
        return None
    return int(m.group(1)), int(m.group(2) or 0)


def local(path: Path) -> dict:
    if not path.exists() or not path.stat().st_size:
        return {"available": False, "version": None, "size_bytes": 0, "counts": {}}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as conn:
            conn.execute('BEGIN')
            meta = {}
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                meta = dict(conn.execute("SELECT key, value FROM meta"))
            counts: dict[str, int] = {}
            for tbl in _COUNT_TABLES:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone():
                    counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                else:
                    counts[tbl] = 0
        return {
            "available": True,
            "version": meta.get(VERSION_KEY),
            "size_bytes": path.stat().st_size,
            "built_at": {
                "rail_graph": meta.get("osm_rail_graph_built_at"),
                "emu_archive": meta.get("emu_archive_imported_at"),
                "photo_spots": meta.get("photo_spot_clean_imported_at"),
                "rail_lore": meta.get("rail_lore_qa_at") or meta.get("rail_lore_updated_at"),
            },
            "counts": counts,
        }
    except sqlite3.Error as error:
        if dictionary.is_busy(error):
            raise github.UpdateError('busy', '数据包正在使用，请稍后重试') from None
        raise github.UpdateError("local_invalid", "本地数据库格式无效") from None


async def check(path: Path) -> dict:
    current = await dictionary.run_io(local, path)
    releases=[]
    for page in range(1,21):
        endpoint='releases?per_page=50'+(f'&page={page}' if page>1 else '')
        batch = await github.metadata(github.APP_REPO, endpoint, accepts=lambda rows: any(
            isinstance(row, dict) and not row.get("draft") and not row.get("prerelease")
            and pack_tag_key(row.get("tag_name")) and any(isinstance(a,dict) and a.get("name") == ASSET_NAME
                                                       for a in row.get("assets", [])) for row in rows))
        if not isinstance(batch,list):
            raise github.UpdateError('metadata','数据包发布信息格式无效')
        releases.extend(batch)
        if len(batch)<50:
            break
    else:
        raise github.UpdateError('metadata','数据包发布列表过长，请使用独立数据索引')
    valid = [
        r
        for r in releases
        if isinstance(r, dict)
        and not r.get("draft")
        and not r.get("prerelease")
        and pack_tag_key(r.get("tag_name"))
    ]
    if not valid:
        return {
            "component": "data_pack",
            "status": "ok",
            "current": current,
            "latest_version": None,
            "update_available": False,
            "asset": None,
            "release_url": None,
            "notes": "",
            "note": "尚未发布独立的离线数据包版本",
        }

    chosen = None
    asset = None
    for candidate in sorted(valid, key=lambda r: pack_tag_key(r["tag_name"]), reverse=True):
        tag = candidate["tag_name"]
        raw = next(
            (a for a in candidate.get("assets", []) if isinstance(a, dict) and a.get("name") == ASSET_NAME),
            None,
        )
        if raw is not None:
            asset = github.asset_info(raw, github.APP_REPO, tag, MAX_COMPRESSED_BYTES)
            chosen = candidate
            break

    if chosen is None or asset is None:
        return {
            "component": "data_pack",
            "status": "ok",
            "current": current,
            "latest_version": None,
            "update_available": False,
            "asset": None,
            "release_url": None,
            "notes": "",
            "note": "最新数据包发布缺少 dict.db.gz 文件",
        }

    tag = chosen["tag_name"]
    cur_key = pack_tag_key(current.get("version"))
    new_key = pack_tag_key(tag)
    return {
        "component": "data_pack",
        "status": "ok",
        "current": current,
        "latest_version": tag,
        "update_available": (not cur_key) or (new_key is not None and new_key > cur_key),
        "asset": asset,
        "release_url": f"https://github.com/{github.APP_REPO}/releases/tag/{tag}",
        "published_at": chosen.get("published_at"),
        "notes": chosen.get("body") or "",
    }


def install_pack(gz_path: Path, target_path: Path, version: str, job_id=None, guard=None) -> dict:
    """Validate a complete snapshot, then merge datasets in one SQLite transaction."""
    if not pack_tag_key(version):
        raise github.UpdateError('release', '数据包版本无效')
    target_path.parent.mkdir(parents=True, exist_ok=True)
    # A read-only WAL snapshot may leave -shm and -wal files open until
    # disconnect. Give this attempt an isolated directory for all three.
    with tempfile.TemporaryDirectory(prefix=".dict-pack-", dir=target_path.parent) as staging:
        temp_db = Path(staging) / "dict.db"

        written = 0
        try:
            if gz_path.stat().st_size > MAX_COMPRESSED_BYTES:
                raise github.UpdateError('size', '压缩数据包超过允许体积上限')
            with gzip.open(gz_path, "rb") as src, temp_db.open("wb") as dst:
                while True:
                    chunk = src.read(256 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_DECOMPRESSED_BYTES:
                        raise github.UpdateError("size", "解压后的数据库超过允许体积上限")
                    dst.write(chunk)
        except github.UpdateError:
            raise
        except Exception as exc:
            raise github.UpdateError("corrupt_archive", f"数据包解压失败：{type(exc).__name__}") from None

        try:
            with closing(sqlite3.connect(temp_db.resolve().as_uri()+'?mode=ro', uri=True)) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'meta', *dictionary.GTFS_TABLES} <= tables:
                    raise github.UpdateError("invalid_db", "数据包缺少必要数据表")
                meta=dict(conn.execute('SELECT key,value FROM meta'))
                if meta.get(VERSION_KEY) and meta[VERSION_KEY] != version:
                    raise github.UpdateError('release', '数据包内容版本与发布版本不一致')
        except github.UpdateError:
            raise
        except sqlite3.Error:
            raise github.UpdateError("invalid_db", "数据包不是有效的 SQLite 数据库") from None

        # merge validates all GTFS records and runs quick_check under one
        # pinned read transaction before any writes to the destination.
        result=dictionary.merge(temp_db,target_path,bundled=True,pack_version=version,job_id=job_id,guard=guard)
        return {**result, "current": local(target_path)}
