"""Tests for standalone `data-YYYYMMDD` database pack updates & reception, decoupled from App releases."""
from __future__ import annotations

import asyncio
import gzip
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.data import data_export, rail_lore
from app.updates import data_pack, software
from app.updates.dictionary_schema import SCHEMA


def _build_full_pack_gz(root: Path, filename: str, *, gtfs_tag: str, lore_term: str, lore_ts: str = "2026-12-10T00:00:00Z") -> Path:
    src_db = root / f"{filename}.sqlite"
    conn = sqlite3.connect(src_db)
    conn.executescript(SCHEMA)
    conn.executescript(
        f"""
        INSERT INTO meta VALUES ('gtfs_tag','{gtfs_tag}');
        INSERT INTO meta VALUES ('photo_spot_clean_imported_at','{lore_ts}');
        INSERT INTO meta VALUES ('rail_lore_updated_at','{lore_ts}');
        INSERT INTO g_stop VALUES ('STN_BJ', '北京南', 39.865, 116.378);
        INSERT INTO g_trip VALUES ('G1','R','G1',0);
        INSERT INTO g_stop_time VALUES ('G1',1,'STN_BJ','06:00','06:00',0);
        INSERT INTO photo_spot_clean(spot_id,url,name,city,stations_json,lines_json,subjects_json,status,confidence,evidence_json,cleaned_at)
        VALUES ('psc_1','https://example.org','万芳桥','北京','["北京南"]','["京沪高铁"]','[]','active','L1_verified','[]','{lore_ts}');
        INSERT INTO rail_lore(term,aliases,category,formal_ref,summary,usage_hint,mentions,confidence)
        VALUES ('{lore_term}','["测试别名"]','动车外号','CR400AF','测试热梗说明','例句',10,'high');
        """
    )
    conn.commit()
    conn.close()

    gz_path = root / filename
    with src_db.open("rb") as f_in, gzip.open(gz_path, "wb") as f_out:
        f_out.write(f_in.read())
    return gz_path


def test_pack_tag_key_and_software_isolation():
    assert data_pack.pack_tag_key("data-20261208") == (20261208, 0)
    assert data_pack.pack_tag_key("data-20261208-2") == (20261208, 2)
    assert data_pack.pack_tag_key("v2.0.1") is None
    # Software updater must strictly ignore data-* tags
    assert software.version("data-20261208") is None
    assert software.version("v2.0.1") == (2, 0, 1)


def test_install_pack_decompresses_validates_and_swaps():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        gz_path = _build_full_pack_gz(root, "dict.db.gz", gtfs_tag="gtfs-20261207-000000", lore_term="红神")
        target_db = root / "dict.db"

        res = data_pack.install_pack(gz_path, target_db, "data-20261208")
        assert res["status"] == "updated"
        assert res["current"]["version"] == "data-20261208"
        assert res["current"]["counts"]["g_stop"] == 1
        assert res["current"]["counts"]["photo_spot_clean"] == 1
        assert res["current"]["counts"].get("rail_lore", 0) == 1


def test_db_update_reception_hotswap_and_readback():
    """End-to-end DB update reception: v1 -> v2 hot-swap, immediate readback, and corrupt pack rollback safety."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        target_db = root / "dict.db"

        gz_v1 = _build_full_pack_gz(root, "dict-v1.db.gz", gtfs_tag="gtfs-20261208-000000", lore_term="老梗", lore_ts="2026-12-08T00:00:00Z")
        res1 = data_pack.install_pack(gz_v1, target_db, "data-20261208")
        assert res1["status"] == "updated"

        # Receive v2 update over existing dict.db
        gz_v2 = _build_full_pack_gz(root, "dict-v2.db.gz", gtfs_tag="gtfs-20261210-000000", lore_term="新热梗", lore_ts="2026-12-10T00:00:00Z")
        res2 = data_pack.install_pack(gz_v2, target_db, "data-20261210")
        assert res2["status"] == "updated"
        assert res2["current"]["version"] == "data-20261210"

        # Downstream readers must immediately see the updated DB contents
        with patch.object(rail_lore, "db_path", return_value=target_db), patch.object(
            data_export, "db_path", return_value=target_db
        ):
            hits = rail_lore.search_knowledge("新热梗", limit=5)
            assert hits and hits[0]["term"] == "新热梗"
            exported = data_export.query_dataset("rail_lore", keyword="新热梗", limit=5)
            assert exported["exported_rows"] == 1
            assert exported["rows"][0]["term"] == "新热梗"

        # Receiving a corrupted pack must fail safely without clobbering existing dict.db
        bad_gz = root / "corrupt.db.gz"
        bad_gz.write_bytes(b"not-a-valid-gzip-stream")
        try:
            data_pack.install_pack(bad_gz, target_db, "data-20261211")
            raise AssertionError("corrupt pack should have raised")
        except Exception:
            pass

        with patch.object(rail_lore, "db_path", return_value=target_db):
            hits_after = rail_lore.search_knowledge("新热梗", limit=5)
            assert hits_after and hits_after[0]["term"] == "新热梗"


def test_check_selects_latest_data_tag_only():
    fake_releases = [
        {
            "tag_name": "v2.0.1",
            "draft": False,
            "prerelease": False,
            "assets": [{"name": "OpenRailFanAI-2.0.1-arm64-release.apk", "size": 1000, "id": 1, "digest": "sha256:" + "a" * 64, "browser_download_url": "https://github.com/Xiao-John/OpenRailFanAI/releases/download/v2.0.1/OpenRailFanAI-2.0.1-arm64-release.apk"}],
        },
        {
            "tag_name": "data-20261208",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-12-08T00:00:00Z",
            "body": "offline data pack",
            "assets": [{"name": "dict.db.gz", "size": 123456, "id": 2, "digest": "sha256:" + "b" * 64, "browser_download_url": "https://github.com/Xiao-John/OpenRailFanAI/releases/download/data-20261208/dict.db.gz"}],
        },
    ]
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / "dict.db"
        with patch("app.updates.github.metadata", AsyncMock(return_value=fake_releases)):
            res = asyncio.run(data_pack.check(target))
        assert res["latest_version"] == "data-20261208"
        assert res["update_available"] is True
        assert res["asset"]["name"] == "dict.db.gz"


def test_github_metadata_etag_304_cache():
    from app.updates import github
    github.clear_metadata_cache()
    seen_headers = []

    class FakeResp:
        def __init__(self, status_code: int, body: bytes = b"", headers: dict | None = None):
            self.status_code = status_code
            self._body = body
            self.headers = headers or {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        async def aiter_bytes(self):
            if self._body:
                yield self._body

    responses = [
        FakeResp(200, b'{"tag_name":"v2.2.0"}', {"ETag": '"etag-v220"'}),
        FakeResp(304, b"", {}),
    ]

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None):
            seen_headers.append(dict(headers or {}))
            return responses.pop(0)

    with patch("app.updates.github.httpx.AsyncClient", FakeClient):
        first = asyncio.run(github.metadata(github.APP_REPO, "releases/latest"))
        second = asyncio.run(github.metadata(github.APP_REPO, "releases/latest"))
    assert first == {"tag_name": "v2.2.0"}
    assert second == {"tag_name": "v2.2.0"}
    assert "If-None-Match" not in seen_headers[0]
    assert seen_headers[1].get("If-None-Match") == '"etag-v220"'
    github.clear_metadata_cache()


if __name__ == "__main__":
    test_pack_tag_key_and_software_isolation()
    test_install_pack_decompresses_validates_and_swaps()
    test_db_update_reception_hotswap_and_readback()
    test_check_selects_latest_data_tag_only()
    test_github_metadata_etag_304_cache()
    print("test_data_pack_update ALL PASS ✔")
