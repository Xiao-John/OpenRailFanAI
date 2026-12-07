"""Unit tests for local offline EMU fleet archive (EMU-Archive) and emu_routing enrichment."""
from __future__ import annotations

import asyncio
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.data import emu_archive
from app.tools.emu_routing import EmuRoutingTool


def _build_fixture_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(emu_archive.SCHEMA)
    conn.executemany(
        "INSERT INTO emu_archive VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                "CR400BF3001",
                "CR400BF-3001",
                "3001",
                "CR400BF",
                None,
                "CR400",
                "复兴号",
                "长客",
                "8编组",
                "上海局",
                "南京动车段",
                "南京南所",
                "在役",
                None,
                "2026-12-07T00:00:00+00:00",
            ),
            (
                "CR400BF3002",
                "CR400BF-3002",
                "3002",
                "CR400BF",
                None,
                "CR400",
                "复兴号",
                "长客",
                "8编组",
                "上海局",
                "上海动车段",
                "南京南所",
                "在役",
                None,
                "2026-12-07T00:00:00+00:00",
            ),
        ],
    )
    conn.commit()
    conn.close()


def test_exact_and_prefix_lookup():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)

        info = emu_archive.lookup_emu("CR400BF-3001", db_path=db)
        assert info is not None
        assert info["bureau"] == "上海局"
        assert info["operation_depot"] == "南京南所"
        assert "上海局" in emu_archive.format_allocation(info)
        assert "南京南所" in emu_archive.format_allocation(info)

        # Compact key also matches
        assert emu_archive.lookup_emu("cr400bf3001", db_path=db)["display_name"] == "CR400BF-3001"

        total, rows = emu_archive.lookup_prefix("CR400BF", db_path=db)
        assert total == 2 and len(rows) == 2


def test_emu_routing_offline_fallback():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)

        class _BrokenClient:
            async def get(self, *args, **kwargs):
                raise RuntimeError("network offline")

        with patch.object(emu_archive, "_db_path", return_value=db), patch(
            "app.tools.emu_routing.get_client", AsyncMock(return_value=_BrokenClient())
        ):
            res = asyncio.run(EmuRoutingTool().invoke({"emu_no": "CR400BF-3001"}))
            assert res.ok, res.error
            assert res.data["source"] == "local_emu_archive"
            assert res.data["archive"]["bureau"] == "上海局"
            assert "南京南所" in res.text


if __name__ == "__main__":
    test_exact_and_prefix_lookup()
    test_emu_routing_offline_fallback()
    print("test_emu_archive ALL PASS ✔")
