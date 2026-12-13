"""Compare local route alternatives using the original directed edges of one graph."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
import math
from pathlib import Path

from app.data import rail_graph as graph

_GRAPH = "local://dict.db/rail_graph"
_LINE = "local://dict.db/line_station"
_TRACK = "osm_track_geometry"


@dataclass
class _Trace:
    src: int
    steps: list[graph._Step]

    def edges(self):
        u = self.src
        for v, km, line in self.steps:
            yield u, v, km, line
            u = v


def _matching_edges(baseline: _Trace, candidate: _Trace) -> tuple[set[int], set[int]]:
    """Longest in-order match to a simple shortest path, O(n log n).

    The baseline has no repeated vertices. Match each edge at most once, in
    direction of travel, even when a forced waypoint causes backtracking.
    """
    positions = {edge: i for i, edge in enumerate(baseline.edges())}
    tails, ends, links = [], [], {}
    for j, edge in enumerate(candidate.edges()):
        i = positions.get(edge)
        if i is None:
            continue
        k = bisect_left(tails, i)
        if k < len(tails) and tails[k] == i:
            continue
        links[j] = (i, ends[k - 1] if k else None)
        if k == len(tails):
            ends.append(j)
            tails.append(i)
        else:
            ends[k], tails[k] = j, i
    left, right = set(), set()
    j = ends[-1] if ends else None
    while j is not None:
        right.add(j)
        i, j = links[j]
        left.add(i)
    return left, right


def _pieces(g, trace: _Trace, shared: set[int], role: str) -> list[dict] | None:
    """Simplify only after the boundaries between shared and different track are known."""
    points = [g.point(trace.src)] + [g.point(v) for v, _, _ in trace.steps]
    if not all(-90 <= lat <= 90 and -180 <= lon <= 180 for lat, lon in points) or len(set(points)) < 2:
        return None
    cuts = [0] + [i for i in range(1, len(trace.steps)) if ((i - 1) in shared) != (i in shared)] + [len(trace.steps)]
    if len(cuts) > 65:
        return None
    indices = graph._geometry_indices(points, set(cuts))
    pieces = []
    for a, b in zip(cuts, cuts[1:]):
        if a in shared and role != "baseline":
            continue
        pieces.append({"role": "shared" if a in shared else role,
                       "points": [list(points[i]) for i in indices[bisect_left(indices, a):bisect_left(indices, b) + 1]]})
    return pieces


def _difference(g, base: _Trace, other: _Trace) -> dict:
    shared, matched = _matching_edges(base, other)
    km = math.fsum(base.steps[i][1] for i in shared)
    result = {"shared_km": round(km, 1)}
    left = _pieces(g, base, shared, "baseline")
    right = _pieces(g, other, matched, "alternative")
    if left is not None and right is not None:
        result["overlay"] = left + right

    if len(shared) == len(base.steps) == len(other.steps):
        result["difference_note"] = "两条径路完全重合。"
        return result
    if not shared:
        result["difference_note"] = "未找到同向共用的轨道区段。"
        return result

    # Describe the outer bounds of the differences. Intermediate shared runs
    # remain visible in the schematic even if there are multiple divergences.
    prefix = suffix = 0
    while prefix in shared and prefix in matched:
        prefix += 1
    while len(base.steps) - 1 - suffix in shared and len(other.steps) - 1 - suffix in matched:
        suffix += 1
    def location(index):
        node = base.src if index == 0 else base.steps[index - 1][0]
        return g.node_station.get(node) or f"距起点 {math.fsum(s[1] for s in base.steps[:index]):.1f} km 处"
    start = location(prefix)
    end = location(len(base.steps) - suffix)
    if prefix + suffix >= len(base.steps):
        result["difference_note"] = f"在{start}附近出现绕行。"
    elif base.src != other.src or base.steps[-1][0] != other.steps[-1][0]:
        # Named-line traces start/end on the main line instead of the station
        # connector. Their endpoints may represent different physical nodes.
        result["difference_note"] = "指定线路按正线计算，站场连接段可能不同。共用里程只统计核对到的同向轨道。"
    else:
        result["difference_note"] = f"在{start}首次分开，在{end}最后汇合。"
    return result


def _track_nodes(g, station: str, line: str) -> set[int]:
    """Use the same virtual station connectors as build_osm_rail_graph.extract_line_stations."""
    hub = g.station_nodes.get(station)
    if hub is None:
        return set()
    candidates = {hub} | {v for v, km, name, _ in g.adj[hub] if not name and km <= 0.25}
    return {v for v in candidates if any(edge[2] == line for edge in g.adj[v])}


def _align_line(g, option: dict) -> _Trace | None:
    """Require every recorded station, in order, at its recorded line mileage."""
    if option.get("is_partial") or option.get("mileage_basis") != _TRACK:
        return None
    line, rows = option["line"], option["route"]
    candidates = [_track_nodes(g, row["station"], line) for row in rows]
    if not all(candidates) or any(row["cum_km"] is None for row in rows):
        return None
    # A stored cumulative difference can contain two independent 0.05 km
    # rounding errors. Do not relax the bound just to obtain a diagram.
    tolerance = 0.100001
    best = None
    ambiguous = False
    for src in sorted(candidates[0]):
        for dst in sorted(candidates[-1]):
            if src == dst:
                continue
            path = graph._shortest_leg(g, src, dst, False, only_line=line)
            if not path or abs(math.fsum(s[1] for s in path) - option["total_km"]) > tolerance:
                continue
            vertices = [src] + [s[0] for s in path]
            positions = {v: i for i, v in enumerate(vertices)}
            distances = [0.0]
            for _, km, _ in path:
                distances.append(distances[-1] + km)
            indices, errors = [0], []
            for row, nodes in zip(rows[1:-1], candidates[1:-1]):
                # The offline builder emits each station hub at its first
                # connector. Two hubs may share that connector and mileage.
                matches = [positions[v] for v in nodes if v in positions and positions[v] >= indices[-1]
                           and (positions[v] != indices[-1] or row["cum_km"] == rows[len(indices) - 1]["cum_km"])
                           and (positions[v] != len(path) or row["cum_km"] == option["total_km"])
                           and abs(distances[positions[v]] - row["cum_km"]) <= tolerance]
                if not matches:
                    break
                index = min(matches, key=lambda i: abs(distances[i] - row["cum_km"]))
                indices.append(index)
                errors.append(abs(distances[index] - row["cum_km"]))
            else:
                indices.append(len(path))
                score = math.fsum(errors) + abs(distances[-1] - option["total_km"])
                if best is None or score < best[0] - 1e-8:
                    best = (score, _Trace(src, path), indices)
                    ambiguous = False
                elif abs(score - best[0]) <= 1e-8:
                    ambiguous = True
    # Different platform tracks can fit the reported station mileages equally
    # well. Keep the mileage and omit claims about exactly which track was used.
    if best is None or ambiguous:
        return None
    _, trace, indices = best
    # Keep the alignment for track comparisons. The individual station diagram
    # requires distinct ordered markers for its stop-by-stop interaction.
    if len(set(indices)) == len(indices):
        graph._attach_geometry(option, g, trace.src, trace.steps, indices, set())
    return trace


def _snapshot(path: Path, origin: str, destination: str, line: str):
    """Pin both inputs or retry once if the installed dictionary changed mid-read."""
    for _ in range(2):
        try:
            before = graph._snapshot_key(path)
            g = graph._load_graph(path)
            if not line:
                return g, None
            start, end = origin, destination
            if g:
                start = (graph._resolve_station_node(g, origin) or (None, origin))[1]
                end = (graph._resolve_station_node(g, destination) or (None, destination))[1]
            named = graph.local_line_stations(line, start, end, db_path=path)
            if before == graph._snapshot_key(path):
                return g, named
        except OSError:
            continue
    raise ValueError("本地轨网尚未就绪或正在更新，请稍后重试")


def compare_routes(
    origin: str, destination: str, via: list[str], line: str, *, db_path: Path | None = None,
) -> list[dict]:
    """Return baseline, then each requested independent alternative, including failures."""
    if not origin or not destination or origin == destination or not (via or line) or len(via) > graph.MAX_VIA_STATIONS:
        raise ValueError("请填写不同的起终点，并提供经由站或指定线路")
    g, named = _snapshot((db_path or graph._db_path()).resolve(), origin, destination, line)
    endpoints = {"from_station": origin, "to_station": destination}
    options = []

    def solve(stops: list[str]):
        fields = dict(endpoints, mode="shortest", via_stations=stops, sources=[_GRAPH])
        if g is None:
            return dict(fields, error="本地轨网尚未就绪，请先更新离线词典"), None
        data, steps, error = graph._solve_route(g, [origin, *stops, destination], True)
        if not data:
            return dict(fields, error=error), None
        fields.update(data)
        fields.update(mileage_basis=_TRACK, total_km_confident=True, source="local_osm_graph",
                      note="本地 OpenStreetMap 与 GTFS 轨网，含站场连接估算。途经节点不代表列车停站。")
        return fields, _Trace(g.station_nodes[data["from_station"]], steps)

    baseline, trace = solve([])
    options.append(baseline)

    def append(option, alternative):
        if option.get("error"):
            options.append(option)
            return
        if not trace:
            option["difference_note"] = "最短径路暂不可用。"
        elif option["mileage_basis"] != baseline["mileage_basis"]:
            option["difference_note"] = "客运运价里程与轨道几何里程口径不同，分别列示。"
        elif option.get("is_partial") or not option.get("total_km_confident"):
            option["difference_note"] = "区间里程资料不完整，暂不计算差值。"
        elif any(option[k] != baseline[k] for k in endpoints):
            option["difference_note"] = "起终点记录不同，暂不计算差值。"
        else:
            option["delta_km"] = round(option["total_km"] - baseline["total_km"], 1)
            if alternative:
                option.update(_difference(g, trace, alternative))
            else:
                option["difference_note"] = "未能逐站核对指定线路的轨迹，仅对比资料里程。"
        options.append(option)

    if via:
        append(*solve(via))
    if line:
        fields = dict(endpoints, mode="designated", line=line, sources=[_LINE])
        if named is None:
            fields["error"] = f"本地线路库未收录 {line} 的该区间，请核对线路与起终点。"
            append(fields, None)
        else:
            fields.update(named)
            last = fields["route"][-1]
            fields.update(total_km=last["cum_km"], total_km_confident=last["cum_from_total"],
                          note="本地 OpenStreetMap 线路里程，按正线累计，不含站场连接。"
                          if fields["mileage_basis"] == _TRACK else "本地黄河铁路网客运运价里程。")
            aligned = _align_line(g, fields) if g and fields["total_km_confident"] else None
            if aligned:
                fields["sources"].append(_GRAPH)
            append(fields, aligned)
    return options
