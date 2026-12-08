"""Tests for standalone `data-YYYYMMDD` database pack updates, decoupled from App releases."""
from __future__ import annotations

import asyncio
import gzip
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.updates import data_pack, software
from app.updates.dictionary_schema import SCHEMA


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
        src_db = root / "src.db"
        conn = sqlite3.connect(src_db)
        conn.executescript(SCHEMA)
        conn.executescript(
            """
            INSERT INTO meta VALUES ('gtfs_tag','gtfs-20261207-000000');
            INSERT INTO meta VALUES ('photo_spot_clean_imported_at','2026-12-08T00:00:00Z');
            INSERT INTO g_stop VALUES ('STN_BJ', '北京南', 39.865, 116.378);
            INSERT INTO g_trip VALUES ('G1','R','G1',0);
            INSERT INTO g_stop_time VALUES ('G1',1,'STN_BJ','06:00','06:00',0);
            INSERT INTO photo_spot_clean(spot_id,url,name,city,stations_json,lines_json,subjects_json,status,confidence,evidence_json,cleaned_at)
            VALUES ('psc_1','https://example.org','万芳桥','北京','[]','[]','[]','uncertain','L3_needs_review','[]','2026-12-08T00:00:00Z');
            """
        )
        conn.commit()
        conn.close()

        gz_path = root / "dict.db.gz"
        with src_db.open("rb") as f_in, gzip.open(gz_path, "wb") as f_out:
            f_out.write(f_in.read())

        target_db = root / "dict.db"
        res = data_pack.install_pack(gz_path, target_db, "data-20261208")
        assert res["status"] == "updated"
        assert res["current"]["version"] == "data-20261208"
        assert res["current"]["counts"]["g_stop"] == 1
        assert res["current"]["counts"]["photo_spot_clean"] == 1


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


if __name__ == "__main__":
    test_pack_tag_key_and_software_isolation()
    test_install_pack_decompresses_validates_and_swaps()
    test_check_selects_latest_data_tag_only()
    print("test_data_pack_update ALL PASS ✔")
