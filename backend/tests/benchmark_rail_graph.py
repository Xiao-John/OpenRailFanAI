"""Read-only local graph benchmark and independent one-way Dijkstra cross-check.

Run from backend with PYTHONPATH=. .venv/bin/python tests/benchmark_rail_graph.py
The timed calls use the core engine without drawing a shape. The separate
correctness pass also checks waypoint coordinates on the current engine.
"""
from __future__ import annotations

import argparse
import collections
from contextlib import closing
import hashlib
import heapq
import json
import math
from pathlib import Path
import platform
import random
import sqlite3
import statistics
import time

from app.data import rail_graph


CASES = (
    ("北京南", "天津南"),
    ("杭州东", "南京南"),
    ("拉萨", "日喀则"),
    ("北京南", "上海虹桥"),
    ("广州南", "成都东"),
    ("乌鲁木齐", "哈尔滨"),
    ("广州", "成都"),
)


def _reference(adj: dict, src: int, dst: int) -> float | None:
    queue = [(0.0, src)]
    best = {src: 0.0}
    while queue:
        distance, u = heapq.heappop(queue)
        if distance > best[u]:
            continue
        if u == dst:
            return distance
        for v, km in adj[u]:
            if distance + km < best.get(v, math.inf):
                best[v] = distance + km
                heapq.heappush(queue, (best[v], v))
    return None


def _sha256(path: Path) -> str:
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def benchmark(path: Path, samples: int, random_pairs: int, seed: int) -> dict:
    if samples < 1 or random_pairs < 0:
        raise ValueError("samples must be positive and random-pairs nonnegative")
    report = {
        "python": platform.python_version(),
        "machine": platform.machine(),
        "database_sha256": _sha256(path),
        "engine_sha256": _sha256(Path(rail_graph.__file__)),
        "samples_per_case": samples,
        "seed": seed,
        "cases": {},
    }
    rail_graph.invalidate_cache()
    start = time.perf_counter()
    cpu_start = time.process_time()
    graph = rail_graph._load_graph(path)
    report["cold_load_cpu_ms"] = round((time.process_time() - cpu_start) * 1000, 4)
    report["cold_load_ms"] = round((time.perf_counter() - start) * 1000, 4)
    if not graph:
        raise ValueError("No usable railway graph in dictionary")

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        stations = db.execute(
            "SELECT station,node_id,lat,lon FROM rail_graph_node WHERE station != '' ORDER BY station"
        ).fetchall()
        names = {name: node_id for name, node_id, _, _ in stations}
        coords = {name: [lat, lon] for name, _, lat, lon in stations}
        report["station_count"] = len(names)
        adj = collections.defaultdict(list)
        for u, v, km in db.execute("SELECT u,v,dist_km FROM rail_graph_edge WHERE is_freight=0 AND dist_km>=0"):
            adj[u].append((v, km))
            adj[v].append((u, km))

    shape_options = {"include_geometry": True} if hasattr(rail_graph, "query_route") else {}
    shapes = 0

    def check(a: str, b: str) -> bool:
        nonlocal shapes
        expected = _reference(adj, names[a], names[b])
        result = rail_graph.shortest_route(a, b, db_path=path, **shape_options)
        if expected is None:
            assert result is None, (a, b, result["total_km"])
            return False
        assert result is not None, (a, b, expected)
        assert abs(result["total_km"] - expected) <= 0.0500001, (a, b, result["total_km"], expected)
        if shape_options:
            assert math.isclose(result["total_km_raw"], expected, rel_tol=1e-12, abs_tol=1e-9)
            shape = result["geometry"]
            assert len(shape) <= rail_graph.MAX_GEOMETRY_POINTS
            assert shape[0] == coords[a] and shape[-1] == coords[b]
            for row in result["route"]:
                if "geometry_index" in row:
                    assert shape[row["geometry_index"]] == coords[row["station"]]
            shapes += 1
        return True

    for a, b in CASES:
        if a not in names or b not in names:
            report["cases"][f"{a}→{b}"] = {"status": "missing_station"}
            continue
        check(a, b)
        timings, cpu = [], []
        for _ in range(samples):
            start = time.perf_counter()
            cpu_start = time.process_time()
            result = rail_graph.shortest_route(a, b, db_path=path)
            cpu.append((time.process_time() - cpu_start) * 1000)
            timings.append((time.perf_counter() - start) * 1000)
        report["cases"][f"{a}→{b}"] = {
            "total_km": result["total_km"] if result else None,
            "median_ms": round(statistics.median(timings), 4),
            "median_cpu_ms": round(statistics.median(cpu), 4),
        }
    rng = random.Random(seed)
    stations = list(names)
    connected = sum(check(*rng.sample(stations, 2)) for _ in range(random_pairs))
    report["independent_checks"] = {
        "random_pairs": random_pairs, "random_connected": connected, "shapes_including_fixed_cases": shapes,
    }
    if _sha256(path) != report["database_sha256"] or _sha256(Path(rail_graph.__file__)) != report["engine_sha256"]:
        raise RuntimeError("Dictionary or engine changed during measurement")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/dict.db"))
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--random-pairs", type=int, default=32)
    parser.add_argument("--seed", type=int, default=20261212)
    args = parser.parse_args()
    print(json.dumps(benchmark(args.db, args.samples, args.random_pairs, args.seed), ensure_ascii=False, indent=2))
