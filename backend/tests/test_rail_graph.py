"""Unit tests for local offline OSM+GTFS railway graph & line-station lookup."""
from __future__ import annotations

import asyncio
from contextlib import closing
import math
import random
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


def test_ordered_waypoints_keep_short_hops_and_sum_before_rounding():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript(rail_graph.SCHEMA)
            conn.executemany(
                "INSERT INTO rail_graph_node VALUES (?, ?, ?, ?, ?)",
                [(1, 30, 100, "甲", "-AAA"), (2, 31, 101, "乙", "BBB"), (3, 32, 102, "丙", "CCC")],
            )
            conn.executemany("INSERT INTO rail_graph_edge VALUES (?, ?, ?, ?, 0, 0, 0)", [
                (1, 2, 0.14, "甲乙线"), (2, 3, 0.14, "乙丙线"), (1, 3, 0.1, "甲丙线"),
            ])

        direct = rail_graph.shortest_route("甲", "丙站", db_path=db)
        assert direct["total_km"] == 0.1
        assert "geometry" not in direct
        loop, error = rail_graph.query_route(
            "aaa", "甲", via_stations=["乙火车站", "CCC", "乙"], include_geometry=True, db_path=db,
        )
        assert not error and loop is not None
        assert loop["via_stations"] == ["乙", "丙", "乙"]
        assert loop["total_km"] == 0.6
        assert math.isclose(loop["total_km_raw"], 0.56)
        assert loop["lines"] == ["甲乙线", "乙丙线", "甲乙线"]
        assert [row["station"] for row in loop["route"]] == ["甲", "乙", "丙", "乙", "甲"]
        assert [row["is_via"] for row in loop["route"]] == [False, True, True, True, False]
        assert [row["geometry_index"] for row in loop["route"]] == list(range(5))
        assert [row["km_raw"] for row in loop["route"]] == [0, .14, .14, .14, .14]
        assert loop["geometry"] == [[30, 100], [31, 101], [32, 102], [31, 101], [30, 100]]


def test_waypoint_failures_are_specific_and_never_partial():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        missing, error = rail_graph.query_route("北京南", "上海虹桥", db_path=db)
        assert missing is None and "尚未就绪" in error and not db.exists()
        _build_fixture_db(db)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("DELETE FROM rail_graph_edge WHERE v=-3 AND is_freight=0")
        cases = [
            ("北京南", "北京南站", [], "相邻站点相同"),
            ("北京南", "上海虹桥", ["北京南站"], "相邻站点相同"),
            ("北京南", "上海虹桥", ["济南西", "JGK"], "相邻站点相同"),
            ("北京南", "上海虹桥", ["济南西", " "], "不能为空"),
            ("北京南", "上海虹桥", ["济南西", "缺失站"], "未收录车站“缺失站”"),
            ("北京南", "上海虹桥", ["济南西"], "济南西 → 上海虹桥 暂无连通径路"),
            ("北京南", "上海虹桥", ["济南西"] * 4, "最多可设置 3 个经由站"),
            ("北京南", "上海虹桥", "济南西", "站名列表"),
        ]
        for start, end, via, expected in cases:
            value, error = rail_graph.query_route(start, end, via_stations=via, db_path=db)
            assert value is None and expected in error, (start, end, via, error)


def test_geometry_is_bounded_and_preserves_mandatory_stops():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        n = rail_graph.MAX_GEOMETRY_POINTS + 70
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript(rail_graph.SCHEMA)
            conn.executemany(
                "INSERT INTO rail_graph_node VALUES (?, ?, ?, ?, NULL)",
                [(i, 30 + (i % 3) / 100, 100 + i / 100, f"车站{i}") for i in range(n)],
            )
            conn.executemany(
                "INSERT INTO rail_graph_edge VALUES (?, ?, 1, '干线', 0, 0, 0)",
                [(i, i + 1) for i in range(n - 1)],
            )
        route = rail_graph.shortest_route(
            "车站0", f"车站{n-1}", via_stations=["车站123"], include_geometry=True, db_path=db,
        )
        points = route["geometry"]
        assert len(points) <= rail_graph.MAX_GEOMETRY_POINTS
        assert len(route["route"]) == n and route["total_km"] == n - 1
        assert route["route"][0]["geometry_index"] == 0
        assert route["route"][-1]["geometry_index"] == len(points) - 1
        assert points[route["route"][123]["geometry_index"]] == [30, 101.23]
        for i, row in enumerate(route["route"]):
            if "geometry_index" in row:
                assert points[row["geometry_index"]] == [30 + i % 3 / 100, 100 + i / 100]
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE rail_graph_node SET lat=91 WHERE node_id=9")
        no_shape = rail_graph.shortest_route("车站0", "车站12", include_geometry=True, db_path=db)
        assert no_shape["total_km"] == 12 and "geometry" not in no_shape
        assert all("geometry_index" not in row for row in no_shape["route"])


def test_bidirectional_search_matches_independent_floyd_warshall():
    """All ordered pairs across random multigraphs, including zero/parallel edges."""
    rng = random.Random(20261212)
    n = 15
    with tempfile.TemporaryDirectory() as td:
        for trial in range(8):
            db = Path(td) / f"case-{trial}.db"
            nodes = [(i, f"站{i}") for i in range(n)]
            edges = []
            for _ in range(35):
                u, v = rng.sample(range(n - 1), 2)  # one always isolated
                line = rng.choice(["", "快线", "支线"])
                edges.append((u, v, rng.randrange(0, 40) / 8, line, rng.randrange(2), rng.randrange(4) == 0))
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executescript(rail_graph.SCHEMA)
                conn.executemany("INSERT INTO rail_graph_node VALUES (?, 0, 0, ?, NULL)", nodes)
                conn.executemany("INSERT INTO rail_graph_edge VALUES (?, ?, ?, ?, ?, 0, ?)", edges)
            graph = rail_graph._load_graph(db)
            for fast in (False, True):
                distances = [[math.inf] * n for _ in range(n)]
                for u in range(n):
                    distances[u][u] = 0
                for u, v, km, line, hs, freight in edges:
                    if freight or (fast and not hs and (line or km > .25)):
                        continue
                    distances[u][v] = distances[v][u] = min(distances[u][v], km)
                for k in range(n):
                    for i in range(n):
                        for j in range(n):
                            distances[i][j] = min(distances[i][j], distances[i][k] + distances[k][j])
                for src in range(n):
                    for dst in range(n):
                        if src == dst:
                            continue
                        path = rail_graph._shortest_leg(
                            graph, graph.station_nodes[f"站{src}"], graph.station_nodes[f"站{dst}"], fast,
                        )
                        actual = sum(e[1] for e in path) if path else math.inf
                        assert actual == distances[src][dst], (trial, fast, src, dst, actual, distances[src][dst])


def test_wal_refresh_uses_one_snapshot_for_all_legs_and_escaped_db_path():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict?#.db"
        _build_fixture_db(db)
        with closing(sqlite3.connect(db)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")

            def replace_after_read_begins():
                with writer:
                    writer.execute("UPDATE rail_graph_edge SET dist_km=4 WHERE u=-1 AND highspeed=1")
                    writer.execute("UPDATE rail_graph_edge SET dist_km=9 WHERE u=-2 AND highspeed=1")
                return {}

            with patch.object(rail_graph, "_telecode_lookup", side_effect=replace_after_read_begins):
                before = rail_graph.shortest_route("北京南", "上海虹桥", via_stations=["济南西"], db_path=db)
            after = rail_graph.shortest_route("北京南", "上海虹桥", via_stations=["济南西"], db_path=db)
            assert before["total_km"] == 1318 and after["total_km"] == 13
            assert rail_graph.local_line_stations("京沪高速线", db_path=db)["to_station"] == "上海虹桥"


def test_station_table_supersedes_stale_graph_codes_and_rejects_ambiguous_aliases():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE rail_graph_node SET telecode='VNP' WHERE station='济南西'")
        with patch.object(rail_graph, "_telecode_lookup", return_value={}):
            assert rail_graph.shortest_route("VNP", "上海虹桥", db_path=db) is None
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE station_lookup(name TEXT PRIMARY KEY, code TEXT UNIQUE)")
            conn.execute("INSERT INTO station_lookup VALUES ('北京南','AAA'), ('其他车站','VNP')")
        with patch.object(rail_graph, "_telecode_lookup", return_value={"北京南": "VNP"}):
            result = rail_graph.shortest_route("aaa", "AOH", db_path=db)
            assert [row["telecode"] for row in result["route"]] == ["AAA", "", "AOH"]
            assert rail_graph.shortest_route("VNP", "上海虹桥", db_path=db) is None
            line = rail_graph.local_line_stations("京沪高速线", "AAA", "JGK", db_path=db)
            assert line["stations"] == ["北京南", "济南西"]


def test_suggestions_match_real_names_and_codes_without_loading_graph():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        suggest = rail_graph.route_suggestions
        assert suggest("成都", db_path=db) == [] and not db.exists()
        _build_fixture_db(db)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE rail_graph_node SET telecode='-VNP' WHERE node_id=-1")
            conn.executemany("INSERT INTO rail_graph_node VALUES (?, 0, 0, ?, NULL)", [
                (1, "成都"), (2, "成都东"), (3, "新成都"), (4, "成都西"),
                *((i + 10, f"测试{i}") for i in range(30)),
            ])
            conn.executemany("INSERT INTO line_station(line,seq,station,region) VALUES(?,1,'甲','osm')",
                             [("京沪",), ("新京沪支线",), ("京沪线",)])
        with patch.object(rail_graph, "_load_graph", side_effect=AssertionError("unexpected graph load")), \
                patch.object(rail_graph, "_telecode_lookup", return_value={}), \
                patch.object(rail_graph.sqlite3, "connect", wraps=sqlite3.connect) as connect:
            first = suggest(" 成都 ", db_path=db)
            assert [row["name"] for row in first] == ["成都", "成都东", "成都西", "新成都"]
            first[0]["name"] = "overwritten"
            assert suggest("成都", db_path=db, limit=1) == [{"name": "成都", "telecode": ""}]
            assert suggest("vnp", db_path=db) == [{"name": "北京南", "telecode": "VNP"}]
            assert len(suggest("测试", db_path=db)) == 6
            assert len(suggest("测试", db_path=db, limit=999)) == 20
            assert suggest("测试", db_path=db, limit=-1) == []
            assert suggest("测试", db_path=db, kind="unknown") == []
            assert suggest(" ", db_path=db) == []
            assert suggest("京沪", db_path=db, kind="line") == [
                {"name": "京沪"}, {"name": "京沪线"}, {"name": "京沪高速线"}, {"name": "新京沪支线"},
            ]
            assert suggest("%", db_path=db, kind="line") == []
            assert connect.call_count == 2  # one lightweight query per category
        with closing(sqlite3.connect(db)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            assert suggest("成都", db_path=db)[0]["name"] == "成都"
            with writer:
                writer.execute("UPDATE rail_graph_node SET station='西安北' WHERE node_id=1")
                writer.execute("DELETE FROM line_station WHERE line='京沪高速线'")
            assert suggest("成都", db_path=db)[0]["name"] == "成都东"
            assert suggest("京沪高速线", kind="line", db_path=db) == []


def test_highspeed_filter_keeps_hub_connections_only_and_ignores_bad_weights():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript(rail_graph.SCHEMA)
            conn.executemany("INSERT INTO rail_graph_node VALUES (?, 0, 0, ?, NULL)",
                             [(1, "甲"), (2, None), (3, None), (4, "乙")])
            conn.executemany("INSERT INTO rail_graph_edge VALUES (?, ?, ?, ?, ?, 0, 0)", [
                (1, 2, .2, "", 0), (2, 3, .1, "", 0), (3, 4, .2, "", 0),
                (2, 3, 3, "高速线", 1), (1, 4, "unknown", "", 1),
                (1, 4, math.inf, "", 1), (1, 4, -20, "", 1),
                (1, 5, .1, "", 1), (5, 4, .1, "", 1),  # missing vertex
            ])
        any_track = rail_graph.shortest_route("甲", "乙", db_path=db)
        fast = rail_graph.shortest_route("甲", "乙", prefer_highspeed=True, db_path=db)
        assert any_track["total_km"] == .5 and fast["total_km"] == 3.4
        assert fast["lines"] == ["高速线"]


def test_local_line_station_and_name_constraints():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)
        # The conventional line must not silently resolve to the high-speed route.
        assert rail_graph.local_line_stations("京沪线", db_path=db) is None
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE line_station SET telecode='-VNP' WHERE seq=1")
            conn.execute("UPDATE line_station SET telecode='-00A' WHERE seq=3")
            conn.execute("INSERT INTO line_station(line,seq,station,region) VALUES('旧京沪干线',1,'北京','osm')")
            conn.execute("INSERT INTO line_station(line,seq,station,region) VALUES('旧京沪干线',2,'上海','osm')")
        for raw in ["", "    ", "%", "_", "线", "京%", "京_", "京沪"]:
            assert rail_graph.local_line_stations(raw, db_path=db) is None, raw
        for start, end in [("不在此线", ""), ("", "不在此线"), ("北京南", "北京南站")]:
            assert rail_graph.local_line_stations("京沪高速线", start, end, db_path=db) is None
        with patch.object(rail_graph, "_telecode_lookup", return_value={}):
            route = rail_graph.local_line_stations("京沪高铁", "vnp", "南京南火车站", db_path=db)
        assert route["stations"] == ["北京南", "济南西", "南京南"]
        assert [row["telecode"] for row in route["route"]] == ["VNP", "JGK", ""]
        reverse = rail_graph.local_line_stations("京沪高速线", "上海虹桥", db_path=db)
        assert reverse["to_station"] == "北京南"


def test_local_line_uses_matching_alias_and_reports_partial_cache():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE line_master (line TEXT, from_station TEXT, to_station TEXT)")
            conn.execute("INSERT INTO line_master VALUES('京沪高速线','北京南','上海虹桥')")
            conn.execute("DELETE FROM line_station WHERE seq>2")
            conn.execute("UPDATE line_station SET region='华北'")
        fragment = rail_graph.local_line_stations("京沪高速线", db_path=db)
        assert fragment["is_partial"] and fragment["known_endpoints"] == ["北京南", "上海虹桥"]
        assert fragment["source"] == "local_jprailfan_dict"
        assert fragment["mileage_basis"] == "passenger_tariff_route"
        assert rail_graph.local_line_stations("京沪高速线", "北京南", "上海虹桥", db_path=db) is None
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executemany("INSERT INTO line_station(line,seq,station,region,dist_from_start) "
                             "VALUES('京沪高铁',?,?,'osm',?)", [(1, "北京南", 0), (2, "上海虹桥", 1309.6)])
        for start, end in [("", ""), ("北京南", "上海虹桥")]:
            full = rail_graph.local_line_stations("京沪高速线", start, end, db_path=db)
            assert not full["is_partial"] and full["line"] == "京沪高铁"
            assert full["source"] == "local_osm_dict" and full["mileage_basis"] == "osm_track_geometry"
        exact = rail_graph.local_line_stations("京沪高速线", "北京南", "济南西", db_path=db)
        assert exact["line"] == "京沪高速线" and not exact["is_partial"]


def test_local_line_missing_or_invalid_distances_are_not_zero():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "dict.db"
        _build_fixture_db(db)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE line_station SET dist_from_start=NULL WHERE seq>1")
            conn.execute("UPDATE line_station SET dist_adjacent='406km' WHERE seq=2")
        for start, end, expected in [("北京南", "上海虹桥", [0, 406, 617, 295]),
                                     ("上海虹桥", "北京南", [0, 295, 617, 406])]:
            route = rail_graph.local_line_stations("京沪高速线", start, end, db_path=db)["route"]
            assert [row["km"] for row in route] == expected
            assert route[-1]["cum_km"] == 1318
        for invalid in (None, "-", "-1", "NaN", "inf"):
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE line_station SET dist_adjacent=? WHERE seq=3", (invalid,))
            route = rail_graph.local_line_stations("京沪高速线", db_path=db)["route"]
            assert route[2]["km"] is None and route[2]["cum_km"] is None and "未知" in route[2]["raw_mileage"]
            assert route[3]["km"] == 295 and route[3]["cum_km"] is None
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE line_station SET dist_from_start='12km', dist_adjacent=617 WHERE seq=3")
        repaired = rail_graph.local_line_stations("京沪高速线", db_path=db)
        assert repaired["route"][2]["cum_km"] == 1023
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("DELETE FROM line_station WHERE seq=3")
        gap = rail_graph.local_line_stations("京沪高速线", db_path=db)
        assert gap["is_partial"] and gap["route"][-1]["cum_km"] is None


if __name__ == "__main__":
    test_shortest_route_avoids_freight_and_computes_mileage()
    test_shortest_route_minimizes_kilometers_across_line_changes()
    test_shortest_route_excludes_freight_only_and_invalid_edges()
    test_station_telecode_rejects_malformed_source_value()
    test_shortest_route_keeps_line_changes_between_station_nodes()
    test_station_suffix_normalization()
    test_local_line_stations_slice_and_reverse()
    test_rail_line_tool_uses_local_graph()
    test_ordered_waypoints_keep_short_hops_and_sum_before_rounding()
    test_waypoint_failures_are_specific_and_never_partial()
    test_geometry_is_bounded_and_preserves_mandatory_stops()
    test_bidirectional_search_matches_independent_floyd_warshall()
    test_wal_refresh_uses_one_snapshot_for_all_legs_and_escaped_db_path()
    test_station_table_supersedes_stale_graph_codes_and_rejects_ambiguous_aliases()
    test_suggestions_match_real_names_and_codes_without_loading_graph()
    test_highspeed_filter_keeps_hub_connections_only_and_ignores_bad_weights()
    test_local_line_station_and_name_constraints()
    test_local_line_uses_matching_alias_and_reports_partial_cache()
    test_local_line_missing_or_invalid_distances_are_not_zero()
    print("test_rail_graph ALL PASS ✔")
