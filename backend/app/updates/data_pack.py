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
import os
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
)


def pack_tag_key(tag: str | None) -> tuple[int, int] | None:
    m = re.fullmatch(r"data-(\d{8})(?:-(\d{1,6}))?", str(tag or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2) or 0)


def local(path: Path) -> dict:
    if not path.exists():
        return {"available": False, "version": None, "size_bytes": 0, "counts": {}}
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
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
            },
            "counts": counts,
        }
    except sqlite3.Error:
        raise github.UpdateError("local_invalid", "本地数据库格式无效") from None


async def check(path: Path) -> dict:
    current = local(path)
    releases = await github.metadata(github.APP_REPO, "releases?per_page=50")
    if not isinstance(releases, list):
        raise github.UpdateError("metadata", "数据包发布信息格式无效")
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


def install_pack(gz_path: Path, target_path: Path, version: str) -> dict:
    """Decompress, integrity-check, and atomically swap `dict.db` in place."""
    if not dictionary.LOCK.acquire(blocking=False):
        raise github.UpdateError("busy", "已有词典或数据包更新正在进行")
    temp_db: Path | None = None
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        fd, raw_tmp = tempfile.mkstemp(prefix=".dict-pack-", suffix=".db", dir=target_path.parent)
        os.close(fd)
        temp_db = Path(raw_tmp)

        written = 0
        try:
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
            with closing(sqlite3.connect(temp_db, timeout=10)) as conn:
                check_res = conn.execute("PRAGMA quick_check").fetchone()
                if not check_res or check_res[0] != "ok":
                    raise github.UpdateError("invalid_db", "数据包完整性校验未通过")
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='g_stop'").fetchone():
                    raise github.UpdateError("invalid_db", "数据包缺少核心站点表")
                if conn.execute("SELECT COUNT(*) FROM g_stop").fetchone()[0] <= 0:
                    raise github.UpdateError("invalid_db", "数据包核心站点表为空")
                conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (VERSION_KEY, version))
                conn.commit()
        except github.UpdateError:
            raise
        except sqlite3.Error:
            raise github.UpdateError("invalid_db", "数据包不是有效的 SQLite 数据库") from None

        os.replace(temp_db, target_path)
        temp_db = None

        # Remove stale WAL/SHM sidecars if any existed for the old db
        for suf in ("-wal", "-shm"):
            sidecar = target_path.with_name(target_path.name + suf)
            sidecar.unlink(missing_ok=True)

        # Invalidate in-memory caches so running backend uses the new database immediately
        try:
            from app.data import rail_graph

            rail_graph.invalidate_cache()
        except Exception:
            pass
        try:
            from app.rail_code import lookup as rc_lookup

            rc_lookup._INDEX_STAMP = None
        except Exception:
            pass

        return {"status": "updated", "current": local(target_path)}
    finally:
        if temp_db is not None:
            temp_db.unlink(missing_ok=True)
        dictionary.LOCK.release()
