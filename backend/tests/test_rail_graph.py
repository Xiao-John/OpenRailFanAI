"""Unit tests for local offline OSM+GTFS railway graph & line-station lookup."""
from __future__ import annotations

import asyncio
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.data import rail_graph
from app.tools import rail_line as rl


def _build_fixture_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        rail_graph.SCHEMA
        + """
        CREATE TABLE IF NOT EXISTS line_station (
            line TEXT NOT NULL,
            seq INTEGER NOT NULL,
            station TEXT,
            pinyin TEXT,
            telecode TEXT,
            tmjs_no TEXT,
            bureau TEXT,
            region TEXT,
            dist_from_start TEXT,
            dist_adjacent TEXT,
            is_settlement TEXT,
            settlement_lines TEXT,
            restriction TEXT,
            is_connector INTEGER NOT NULL DEFAULT 0,
            fetched_at TEXT,
            PRIMARY KEY (line, seq)
        );
        """
    )
    # Toy network:
    #   HSR:     北京南(-1) --[京沪高速线 406km]--> 济南西(-2) --[京沪高速线 912km]--> 上海虹桥(-3)
    #   Conv:    北京南(-1) --[京沪线 495km]--> 济南西(-2)
    #   Freight: 济南西(-2) --[济沪货线 850km, is_freight=1]--> 上海虹桥(-3)  (shorter, must be avoided!)
    nodes = [
        (-1, 39.865, 116.378, "北京南", "VNP"),
        (-2, 36.668, 116.891, "济南西", "JGK"),
        (-3, 31.194, 121.320, "上海虹桥", "AOH"),
    ]
    edges = [
        (-1, -2, 406.0, "京沪高速线", 1, 350, 0),
        (-2, -3, 912.0, "京沪高速线", 1, 350, 0),
        (-1, -2, 495.0, "京沪线", 0, 160, 0),
        (-2, -3, 850.0, "济沪货线", 0, 100, 1),
    ]
    conn.executemany("INSERT INTO rail_graph_node VALUES (?, ?, ?, ?, ?)", nodes)
    conn.executemany("INSERT INTO rail_graph_edge VALUES (?, ?, ?, ?, ?, ?, ?)", edges)
    conn.executemany(
        "INSERT INTO line_station(line, seq, station, telecode, region, dist_from_start, dist_adjacent) "
        "VALUES (?, ?, ?, ?, 'osm', ?, ?)",
        [
            ("京沪高速线", 1, "北京南", "VNP", "0.0", "0.0"),
            ("京沪高速线", 2, "济南西", "JGK", "406.0", "406.0"),
            ("京沪高速线", 3, "南京南", "NKH", "1023.0", "617.0"),
            ("京沪高速线", 4, "上海虹桥", "AOH", "1318.0", "295.0"),
        ],
    )
    conn.commit()
    conn.close()


def test_shortest_route_avoids_freight_and_computes_mileage():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)
        rail_graph.invalidate_cache()

        res = rail_graph.shortest_route("北京南", "上海虹桥", db_path=db)
        assert res is not None
        assert res["from_station"] == "北京南"
        assert res["to_station"] == "上海虹桥"
        assert res["lines"] == ["京沪高速线"], res["lines"]
        assert abs(res["total_km"] - 1318.0) < 0.2, res["total_km"]
        assert [r["station"] for r in res["route"]] == ["北京南", "济南西", "上海虹桥"]
        assert res["route"][0]["telecode"] == "VNP"
        assert res["route"][-1]["telecode"] == "AOH"


def test_shortest_route_minimizes_kilometers_across_line_changes():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        conn = sqlite3.connect(str(db))
        try:
            conn.executescript(rail_graph.SCHEMA)
            conn.executemany(
                "INSERT INTO rail_graph_node VALUES (?, 0, 0, ?, NULL)",
                [(1, "A"), (2, "J"), (3, "K"), (4, "B")],
            )
            conn.executemany(
                "INSERT INTO rail_graph_edge VALUES (?, ?, ?, ?, 0, 0, 0)",
                [
                    (1, 2, 1.0, "Red"),
                    (1, 3, 1.25, "Blue"),
                    (3, 2, 0.75, "Blue"),
                    (2, 4, 1.0, "Blue"),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        # A line switch must not hide the physically shortest 2 km route.
        result = rail_graph.shortest_route("A", "B", db_path=db)
        assert result is not None
        assert [row["station"] for row in result["route"]] == ["A", "J", "B"]
        assert result["lines"] == ["Red", "Blue"]
        assert result["total_km"] == 2.0


def test_shortest_route_excludes_freight_only_and_invalid_edges():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)
        with sqlite3.connect(db) as conn:
            conn.execute("DELETE FROM rail_graph_edge WHERE v = -3 AND is_freight = 0")
            conn.execute("INSERT INTO rail_graph_edge VALUES (-1, -3, -1, 'invalid', 0, 0, 0)")
        assert rail_graph.shortest_route("北京南", "上海虹桥", db_path=db) is None


def test_station_telecode_rejects_malformed_source_value():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE rail_graph_node SET telecode = '-VNP' WHERE station = '北京南'")
        with patch.object(rail_graph, "_telecode_lookup", return_value={"北京南": "VNP"}):
            result = rail_graph.shortest_route("北京南", "济南西", db_path=db)
        assert result is not None
        assert result["route"][0]["telecode"] == "VNP"


def test_shortest_route_keeps_line_changes_between_station_nodes():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        with sqlite3.connect(db) as conn:
            conn.executescript(rail_graph.SCHEMA)
            conn.executemany("INSERT INTO rail_graph_node VALUES (?, 0, 0, ?, NULL)", [(1, "A"), (2, None), (3, "B")])
            conn.executemany("INSERT INTO rail_graph_edge VALUES (?, ?, ?, ?, 0, 0, 0)", [(1, 2, 1, "短联络线"), (2, 3, 9, "干线")])
        result = rail_graph.shortest_route("A", "B", db_path=db)
        assert result is not None
        assert result["lines"] == ["短联络线", "干线"]
        assert result["total_km"] == 10


def test_station_suffix_normalization():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)
        rail_graph.invalidate_cache()

        res = rail_graph.shortest_route("北京南站", "济南西火车站", db_path=db)
        assert res is not None
        assert res["from_station"] == "北京南"
        assert res["to_station"] == "济南西"
        assert abs(res["total_km"] - 406.0) < 0.2


def test_local_line_stations_slice_and_reverse():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)

        full = rail_graph.local_line_stations("京沪高铁", db_path=db)
        assert full is not None
        assert full["line"] == "京沪高速线"
        assert full["stations"] == ["北京南", "济南西", "南京南", "上海虹桥"]
        assert abs(full["route"][-1]["cum_km"] - 1318.0) < 0.2

        rev = rail_graph.local_line_stations("京沪高速线", from_station="南京南", to_station="济南西", db_path=db)
        assert rev is not None
        assert rev["stations"] == ["南京南", "济南西"]
        assert abs(rev["route"][-1]["cum_km"] - 617.0) < 0.2


def test_rail_line_tool_uses_local_graph():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)
        rail_graph.invalidate_cache()

        orig_db_path = rail_graph._db_path
        rail_graph._db_path = lambda: db  # type: ignore[assignment]
        try:
            res = asyncio.run(rl.RailLineTool().invoke({"from_station": "北京南", "to_station": "上海虹桥"}))
        finally:
            rail_graph._db_path = orig_db_path  # type: ignore[assignment]
            rail_graph.invalidate_cache()

        assert res.ok, res.error
        assert res.data["source"] == "local_osm_graph"
        assert res.data["mileage_basis"] == "osm_track_geometry"
        assert res.data["lines"] == ["京沪高速线"]
        assert abs(res.data["total_km"] - 1318.0) < 0.2
        assert "local://dict.db/rail_graph" in res.sources


if __name__ == "__main__":
    test_shortest_route_avoids_freight_and_computes_mileage()
    test_shortest_route_minimizes_kilometers_across_line_changes()
    test_shortest_route_excludes_freight_only_and_invalid_edges()
    test_station_telecode_rejects_malformed_source_value()
    test_shortest_route_keeps_line_changes_between_station_nodes()
    test_station_suffix_normalization()
    test_local_line_stations_slice_and_reverse()
    test_rail_line_tool_uses_local_graph()
    print("test_rail_graph ALL PASS ✔")
