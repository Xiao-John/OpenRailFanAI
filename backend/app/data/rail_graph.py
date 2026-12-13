"""Local offline national railway topology graph (sourced from OpenStreetMap PBF + GTFS).

Provides millisecond-level offline shortest-route calculation and local line-station
lookups without depending on external scraping endpoints.
"""
from __future__ import annotations

from array import array
from collections.abc import Callable, Sequence
from contextlib import closing
import heapq
import logging
import math
import re
import sqlite3
import sys
import threading
from pathlib import Path

_log = logging.getLogger("railfan.rail_graph")

TABLES = ("rail_graph_node", "rail_graph_edge")
MAX_VIA_STATIONS = 3
MAX_GEOMETRY_POINTS = 256
DUPLICATE_STATION_ERROR = "相邻站点相同"
_ADMIN_SUFFIX = re.compile(r"(市|省|自治区|特别行政区|地区|自治州|县|区)$")

SCHEMA = """
-- OSM+GTFS 离线全国铁路拓扑图（节点：车站枢纽 + 轨道道岔交叉点）
CREATE TABLE IF NOT EXISTS rail_graph_node (
    node_id  INTEGER PRIMARY KEY,
    lat      REAL NOT NULL,
    lon      REAL NOT NULL,
    station  TEXT,
    telecode TEXT
);
CREATE INDEX IF NOT EXISTS ix_rail_graph_node_station ON rail_graph_node(station);

-- OSM+GTFS 离线全国铁路拓扑图（收缩后的轨道边）
CREATE TABLE IF NOT EXISTS rail_graph_edge (
    u          INTEGER NOT NULL,
    v          INTEGER NOT NULL,
    dist_km    REAL NOT NULL,
    line_name  TEXT NOT NULL DEFAULT '',
    highspeed  INTEGER NOT NULL DEFAULT 0,
    maxspeed   INTEGER NOT NULL DEFAULT 0,
    is_freight INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_rail_graph_edge_u ON rail_graph_edge(u);
CREATE INDEX IF NOT EXISTS ix_rail_graph_edge_v ON rail_graph_edge(v);
"""

_LOCK = threading.Lock()
_CACHE_KEY: tuple | None = None
_GRAPH: _LoadedGraph | None = None
_SUGGEST_LOCK = threading.Lock()
_SUGGESTIONS: dict[str, tuple[tuple, tuple[tuple[str, str], ...]]] = {}


def _norm_station(name: str) -> str:
    s = (name or "").strip()
    for suffix in ("火车站", "高铁站", "铁路站", "客运站", "站"):
        if len(s) > len(suffix) and s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    return s


def strip_admin_suffix(name: str) -> str:
    """Only a candidate. Names such as 沙河市 and 东海县 are real station names."""
    return _ADMIN_SUFFIX.sub("", name.strip()) or name.strip()


def _valid_code(raw: str | None) -> str:
    code = raw.strip() if isinstance(raw, str) else ""
    return code.upper() if len(code) == 3 and code.isascii() and code.isalpha() else ""


def _telecode_lookup() -> dict[str, str]:
    """Read the in-memory fallback without importing the ticket stack on cold startup."""
    rt = sys.modules.get("app.tools._rt12306")
    # An uninitialized station service has no data to contribute to this snapshot.
    stations = rt.all_stations() if getattr(rt, "all_stations", None) else {}
    out = {}
    for name, info in stations.items():
        code = _valid_code(info.get("code") or info.get("telecode"))
        if code:
            out[name] = code
            out.setdefault(_norm_station(name), code)
    return out


def _station_codes(conn: sqlite3.Connection) -> dict[str, str]:
    # Prefer committed station updates from the same SQLite snapshot over a
    # potentially older in-process station service or graph-build metadata.
    codes = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='station_lookup'").fetchone():
        codes = {name: _valid_code(code) for name, code in conn.execute("SELECT name,code FROM station_lookup")}
    return codes or _telecode_lookup()


def _code_resolver(codes: dict[str, str]) -> Callable[[str, str | None], str]:
    assigned = set(codes.values())

    def resolve(station: str, raw: str | None) -> str:
        trusted = codes.get(station) or codes.get(_norm_station(station))
        if trusted:
            return trusted
        # The cached jprailfan table uses "-VNP"; some graph records inherit it.
        code = _valid_code(str(raw or "").strip().removeprefix("-"))
        return "" if code in assigned else code

    return resolve


# Vertices use compact per-snapshot indices, never raw 64-bit OSM IDs. Each edge
# stores (neighbor, km, name, usable in high-speed-only mode). The graph is
# immutable after construction; all search state belongs to the current query.
_Edge = tuple[int, float, str, bool]
_Step = tuple[int, float, str]


class _LoadedGraph:
    __slots__ = ("adj", "station_nodes", "node_station", "node_telecode", "coords", "edge_count")

    def __init__(self) -> None:
        self.adj: list[list[_Edge]] = []
        self.station_nodes: dict[str, int | None] = {}
        self.node_station: dict[int, str] = {}
        self.node_telecode: dict[int, str] = {}
        # Interleaved doubles avoid two boxed floats and a tuple per vertex.
        self.coords = array("d")
        self.edge_count = 0

    @property
    def node_count(self) -> int:
        return len(self.adj)

    def point(self, idx: int) -> tuple[float, float]:
        return self.coords[2 * idx], self.coords[2 * idx + 1]


def _db_path() -> Path:
    from app.data import dict as dict_mod

    return dict_mod.db_path()


def invalidate_cache() -> None:
    global _CACHE_KEY, _GRAPH
    with _LOCK:
        _CACHE_KEY = None
        _GRAPH = None
    with _SUGGEST_LOCK:
        _SUGGESTIONS.clear()


def _read_graph(conn: sqlite3.Connection) -> _LoadedGraph | None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rail_graph_edge'").fetchone():
        return None
    g = _LoadedGraph()
    codes = _station_codes(conn)
    station_code = _code_resolver(codes)
    indices = {}
    aliases = {}
    for node_id, station, telecode, lat, lon in conn.execute(
        "SELECT node_id, station, telecode, lat, lon FROM rail_graph_node"
    ):
        idx = len(g.adj)
        indices[node_id] = idx
        g.adj.append([])
        g.coords.append(lat if isinstance(lat, (float, int)) else math.nan)
        g.coords.append(lon if isinstance(lon, (float, int)) else math.nan)
        if not station:
            continue
        name = str(station).strip()
        if not name:
            continue
        g.node_station[idx] = name
        # Duplicate station names or reused telecodes cannot identify a hub.
        g.station_nodes[name] = None if name in g.station_nodes else idx
        code = station_code(name, telecode)
        if code:
            g.node_telecode[idx] = code
        for alias in (_norm_station(name), code):
            if alias and alias != name:
                aliases[alias] = None if alias in aliases else idx
    for alias, idx in aliases.items():
        g.station_nodes.setdefault(alias, idx)
    # If a newer station catalogue knows a name missing from this graph, do
    # not silently route to another station with a shorter name.
    for name in codes:
        if _ADMIN_SUFFIX.search(name):
            g.station_nodes.setdefault(name, None)

    names = {}
    for a, b, km, line, hs, freight in conn.execute(
        "SELECT u, v, dist_km, line_name, highspeed, is_freight FROM rail_graph_edge"
    ):
        if not isinstance(km, (float, int)) or not math.isfinite(km) or km < 0:
            continue
        u, v = indices.get(a), indices.get(b)
        if u is None or v is None or u == v:
            continue
        g.edge_count += 1
        if freight:
            continue
        name = names.setdefault(line, line) if isinstance(line, str) else ""
        # Virtual station connectors are usable even in high-speed-only mode.
        fast = hs == 1 or (not name and km <= 0.25 and (u in g.node_station or v in g.node_station))
        g.adj[u].append((v, km, name, fast))
        g.adj[v].append((u, km, name, fast))
    return g if g.edge_count and g.node_station else None


def _stamp(path: Path) -> tuple:
    st = path.stat()
    return st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


def _snapshot_key(path: Path) -> tuple:
    try:
        wal_stamp = _stamp(path.with_name(path.name + "-wal"))
    except FileNotFoundError:
        wal_stamp = None
    return str(path), _stamp(path), wal_stamp


def _load_graph(db_path: Path | None = None) -> _LoadedGraph | None:
    global _CACHE_KEY, _GRAPH
    with _LOCK:
        try:
            path = (db_path or _db_path()).resolve()
            key = _snapshot_key(path)
        except OSError:
            return None
        if _GRAPH is not None and _CACHE_KEY == key:
            return _GRAPH

        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
                # A concurrent installation must not mix old nodes and new edges.
                conn.execute("BEGIN")
                graph = _read_graph(conn)
        except sqlite3.Error as exc:
            _log.warning("rail_graph load failed: %s", exc)
            return None
        if graph is not None:
            _GRAPH, _CACHE_KEY = graph, key
            _log.info(
                "rail_graph loaded: %d nodes (%d stations), %d edges",
                graph.node_count, len(graph.node_station), graph.edge_count,
            )
        return graph


def _suggestion_entries(path: Path, kind: str) -> tuple[tuple[str, str], ...]:
    """Retain one immutable name list per kind, independent of graph loading."""
    with _SUGGEST_LOCK:
        key = _snapshot_key(path)
        cached = _SUGGESTIONS.get(kind)
        if cached and cached[0] == key:
            return cached[1]
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.1)) as conn:
            conn.execute("BEGIN")
            if kind == "line":
                entries = tuple(
                    (name, "") for name, in conn.execute("SELECT DISTINCT line FROM line_station")
                    if isinstance(name, str) and name.strip()
                )
            else:
                code = _code_resolver(_station_codes(conn))
                entries = tuple(
                    (name, code(name, raw)) for name, raw in conn.execute(
                        "SELECT station, telecode FROM rail_graph_node WHERE station IS NOT NULL "
                        "GROUP BY station HAVING COUNT(*)=1"
                    ) if isinstance(name, str) and name.strip()
                )
        _SUGGESTIONS[kind] = (key, entries)
        return entries


def route_suggestions(
    text: str, *, kind: str = "station", limit: int = 6, db_path: Path | None = None,
) -> list[dict]:
    """Return literal matches from the local routing dictionary without loading edges."""
    query = text.strip() if isinstance(text, str) else ""
    if not query or kind not in ("station", "line") or type(limit) is not int or limit < 1:
        return []
    try:
        entries = _suggestion_entries((db_path or _db_path()).resolve(), kind)
    except (OSError, sqlite3.Error):
        return []
    token = query.upper() if kind == "station" and query.isascii() and query.isalpha() and len(query) <= 3 else ""
    matches = []
    for name, code in entries:
        if query not in name and not (token and token in code):
            continue
        if query == name or (token and token == code):
            rank = 0
        elif name.startswith(query) or (token and code.startswith(token)):
            rank = 1
        else:
            rank = 2
        matches.append((rank, len(name), name, code))
    return [
        {"name": name, "telecode": code} if kind == "station" else {"name": name}
        for _, _, name, code in sorted(matches)[:min(limit, 20)]
    ]


def _resolve_station_node(g: _LoadedGraph, name: str) -> tuple[int, str] | None:
    raw = name.strip()
    station = _norm_station(raw)
    for key in (raw, station, _valid_code(station), strip_admin_suffix(station)):
        if key in g.station_nodes:
            idx = g.station_nodes[key]
            return (idx, g.node_station[idx]) if idx is not None else None
    return None


def remote_station_names(start: str, end: str) -> tuple[str, str]:
    """Resolve each endpoint independently, preserving ambiguous or disconnected hubs."""
    g = _load_graph()

    def canonical(name: str) -> str:
        if g is not None:
            stop = _resolve_station_node(g, name)
            if stop:
                return stop[1]
            if name in g.station_nodes or _norm_station(name) in g.station_nodes:
                return name
        # Without an index we cannot disambiguate arbitrary county names.
        return name[:-1] if name in ("北京市", "上海市", "天津市", "重庆市") else name

    return canonical(start), canonical(end)


def _shortest_leg(
    g: _LoadedGraph, src: int, dst: int, highspeed: bool, *, only_line: str | None = None,
) -> list[_Step] | None:
    """Bidirectional Dijkstra over undirected, nonnegative, non-freight edges."""
    queues = ([(0.0, src)], [(0.0, dst)])
    distances = ({src: 0.0}, {dst: 0.0})
    parents: tuple[dict[int, _Step], dict[int, _Step]] = ({}, {})
    best = math.inf
    meet = None
    while queues[0] and queues[1]:
        # The first meeting need not be optimal. Stop only once the sum of
        # both frontier minima bounds all paths that have yet to meet.
        left, right = queues[0][0][0], queues[1][0][0]
        if left + right >= best:
            break
        side = 0 if left <= right else 1
        queue = queues[side]
        cost, other = distances[side], distances[1 - side]
        parent = parents[side]
        distance, u = heapq.heappop(queue)
        if distance > cost[u]:
            continue
        for v, km, line, fast in g.adj[u]:
            if (highspeed and not fast) or (only_line is not None and line != only_line):
                continue
            candidate = distance + km
            if candidate >= cost.get(v, math.inf):
                continue
            cost[v] = candidate
            parent[v] = (u, km, line)
            heapq.heappush(queue, (candidate, v))
            if v in other and candidate + other[v] < best:
                best = candidate + other[v]
                meet = v

    if meet is None:
        return None
    # Each step identifies the vertex reached, with the exact incident edge.
    path = []
    cur = meet
    while cur != src:
        previous, km, line = parents[0][cur]
        path.append((cur, km, line))
        cur = previous
    path.reverse()
    cur = meet
    while cur != dst:
        cur, km, line = parents[1][cur]
        path.append((cur, km, line))
    return path


def _geometry_indices(points: list[tuple[float, float]], anchors: set[int]) -> list[int]:
    """Bound the schematic to a fixed point budget while retaining turns.

    Split the segment with the largest projected perpendicular error first.
    Projection is for display simplification only; it never determines mileage.
    """
    if len(points) <= MAX_GEOMETRY_POINTS:
        return list(range(len(points)))
    scale = math.cos(math.radians(sum(p[0] for p in points) / len(points)))
    xy = [(lon * scale, lat) for lat, lon in points]
    heap = []

    def consider(start: int, end: int) -> None:
        ax, ay = xy[start]
        dx, dy = xy[end][0] - ax, xy[end][1] - ay
        length2 = dx * dx + dy * dy
        worst = 0.0
        split = start
        for i in range(start + 1, end):
            x, y = xy[i][0] - ax, xy[i][1] - ay
            t = max(0.0, min(1.0, (x * dx + y * dy) / length2)) if length2 else 0.0
            error = (x - dx * t) ** 2 + (y - dy * t) ** 2
            if error > worst:
                worst, split = error, i
        if worst > 0:
            heapq.heappush(heap, (-worst, split, start, end))

    selected = sorted(anchors)
    for a, b in zip(selected, selected[1:]):
        consider(a, b)
    while heap and len(selected) < MAX_GEOMETRY_POINTS:
        _, split, a, b = heapq.heappop(heap)
        selected.append(split)
        consider(a, split)
        consider(split, b)
    return sorted(selected)


def _attach_geometry(
    result: dict, g: _LoadedGraph, src: int, path: list[_Step], row_indices: list[int], via: set[int],
) -> None:
    # Coordinates are from the contracted OSM graph, not a surveyed track trace.
    points = [g.point(src)] + [g.point(v) for v, _, _ in path]
    if not all(-90 <= lat <= 90 and -180 <= lon <= 180 for lat, lon in points) or len(set(points)) < 2:
        return
    anchors = set(row_indices)
    if len(anchors) > MAX_GEOMETRY_POINTS:
        anchors = {0, len(path), *via}
    selected = _geometry_indices(points, anchors)
    indices = {vertex: i for i, vertex in enumerate(selected)}
    result["geometry"] = [list(points[i]) for i in selected]
    for row, vertex in zip(result["route"], row_indices):
        if vertex in indices:
            row["geometry_index"] = indices[vertex]


def _mileage(km: float | None, total: float | None) -> str:
    parts = []
    if km is not None:
        parts.append(f"{km:g}km")
    if total is not None:
        parts.append(f"总{total:g}km")
    return "/".join(parts) or "里程未知"


def _route_result(
    g: _LoadedGraph, stops: list[tuple[int, str]], path: list[_Step], via: set[int], include_geometry: bool,
) -> dict:
    src, start = stops[0]
    rows = [{
        "line": "", "station": start, "short": start[:1], "telecode": g.node_telecode.get(src, ""),
        "km": 0.0, "cum_km": 0.0, "km_raw": 0.0, "cum_km_raw": 0.0,
        "cum_from_total": True, "raw_mileage": "0km", "is_via": False,
    }]
    row_indices = [0]
    lines: list[str] = []
    line_km: dict[str, float] = {}
    segment = []
    cumulative = 0.0
    for i, (v, km, line) in enumerate(path, 1):
        segment.append(km)
        if line:
            line_km[line] = line_km.get(line, 0.0) + km
            if not lines or lines[-1] != line:
                lines.append(line)
        if v not in g.node_station:
            continue
        distance = math.fsum(segment)
        # Do not collapse an explicitly requested stop, even a very short hop.
        if distance < 0.3 and i != len(path) and i not in via:
            continue
        # Use all original weights for the final sum so reversing the same
        # route cannot move a half-tenth tie across the rounding boundary.
        cumulative = math.fsum(step[1] for step in path) if i == len(path) else cumulative + distance
        name = g.node_station[v]
        leg_km, total = round(distance, 1), round(cumulative, 1)
        rows.append({
            "line": max(line_km, key=line_km.get, default=lines[-1] if lines else ""),
            "station": name, "short": name[:1], "telecode": g.node_telecode.get(v, ""),
            "km": leg_km, "cum_km": total, "km_raw": distance, "cum_km_raw": cumulative,
            "cum_from_total": True, "raw_mileage": _mileage(leg_km, total), "is_via": i in via,
        })
        row_indices.append(i)
        line_km.clear()
        segment.clear()
    result = {
        "from_station": start, "to_station": stops[-1][1],
        "via_stations": [name for _, name in stops[1:-1]],
        "total_km": rows[-1]["cum_km"], "total_km_raw": cumulative, "lines": lines, "route": rows,
    }
    if include_geometry:
        _attach_geometry(result, g, src, path, row_indices, via)
    return result


def query_route(
    from_station: str,
    to_station: str,
    *,
    via_stations: Sequence[str] = (),
    include_geometry: bool = False,
    prefer_highspeed: bool = False,
    db_path: Path | None = None,
) -> tuple[dict | None, str]:
    """Find an ordered route using one graph snapshot; never return partial legs."""
    if not isinstance(via_stations, Sequence) or isinstance(via_stations, (str, bytes)):
        return None, "经由站须为站名列表"
    if len(via_stations) > MAX_VIA_STATIONS:
        return None, f"最多可设置 {MAX_VIA_STATIONS} 个经由站"
    names = (from_station, *via_stations, to_station)
    if any(not isinstance(s, str) or not s.strip() for s in names):
        return None, "站名不能为空"
    g = _load_graph(db_path)
    if g is None:
        return None, "本地轨网尚未就绪，请先更新离线词典"
    result, _, error = _solve_route(g, names, include_geometry, prefer_highspeed)
    return result, error


def _solve_route(
    g: _LoadedGraph, names: Sequence[str], include_geometry: bool, prefer_highspeed: bool = False,
) -> tuple[dict | None, list[_Step], str]:
    """Solve against one supplied snapshot. Comparison needs the unsimplified edge sequence."""
    stops = []
    for name in names:
        stop = _resolve_station_node(g, name)
        if stop is None:
            return None, [], f"本地轨网未收录车站“{name.strip()}”"
        if stops and stop == stops[-1]:
            return None, [], f"{DUPLICATE_STATION_ERROR}（{stop[1]}）"
        stops.append(stop)

    path = []
    via = set()
    for i, ((a, start), (b, end)) in enumerate(zip(stops, stops[1:])):
        leg = _shortest_leg(g, a, b, prefer_highspeed)
        if not leg:
            return None, [], f"本地轨网中 {start} → {end} 暂无连通径路"
        path.extend(leg)
        if i < len(names) - 2:
            via.add(len(path))
    return _route_result(g, stops, path, via, include_geometry), path, ""


def shortest_route(
    from_station: str,
    to_station: str,
    *,
    via_stations: Sequence[str] = (),
    include_geometry: bool = False,
    prefer_highspeed: bool = False,
    db_path: Path | None = None,
) -> dict | None:
    """Minimize non-freight kilometers through the ordered, optional waypoints.

    High-speed mode restricts the graph to high-speed edges and short station
    connectors. Geometry, when requested and available, is a bounded sequence
    of [latitude, longitude] pairs. Call query_route for failure diagnostics.
    """
    result, _ = query_route(
        from_station, to_station, via_stations=via_stations, include_geometry=include_geometry,
        prefer_highspeed=prefer_highspeed, db_path=db_path,
    )
    return result


def _parse_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        value = float(str(raw).strip().lower().removesuffix("km"))
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _line_candidates(conn: sqlite3.Connection, name: str) -> list[str]:
    names = [name]
    if not name.endswith("线"):
        names.append(name + "线")
    for suffix in ("高速铁路", "高速线", "高铁"):
        if name.endswith(suffix):
            stem = name.removesuffix(suffix)
            names.extend(stem + s for s in ("高速线", "高速铁路", "高铁"))
            break
    exact = [
        candidate for candidate in dict.fromkeys(names)
        if conn.execute("SELECT 1 FROM line_station WHERE line=? LIMIT 1", (candidate,)).fetchone()
    ]
    if exact:
        return exact
    # A fragment is useful only if it has a single literal match. Never let
    # SQL wildcards or the largest station count silently select another line.
    # "京沪线" names a different line from "京沪高速线", even when only one
    # of them is cached. Do not broaden an explicit name to a common stem.
    if len(name) < 2 or name.endswith(("线", "铁路", "高铁")):
        return []
    matches = conn.execute(
        "SELECT DISTINCT line FROM line_station WHERE instr(line, ?) > 0 LIMIT 2", (name,)
    ).fetchall()
    return [matches[0][0]] if len(matches) == 1 else []


def _station_index(names: list[str], codes: list[str], wanted: str) -> int | None:
    if wanted in names:
        return names.index(wanted) if names.count(wanted) == 1 else None
    code = _valid_code(wanted)
    if code and codes.count(code) == 1:
        return codes.index(code)
    normalized = [_norm_station(name) for name in names]
    target = _norm_station(wanted)
    return normalized.index(target) if normalized.count(target) == 1 else None


def _line_route(
    line: str, rows: list[sqlite3.Row], names: list[str], codes: list[str], first: int, last: int,
) -> list[dict]:
    # dist_adjacent belongs to the later station in the *stored* order even
    # when the query travels backwards. Preserve unknown mileage across gaps.
    step = 1 if first <= last else -1
    base = _parse_float(rows[first]["dist_from_start"])
    result = []
    previous = base
    cumulative = 0.0
    for idx in range(first, last + step, step):
        absolute = _parse_float(rows[idx]["dist_from_start"])
        if idx == first:
            distance = total = 0.0
        else:
            total = abs(absolute - base) if absolute is not None and base is not None else None
            if total is not None and cumulative is not None and total < cumulative - 1e-9:
                # A broken cumulative counter is not a negative leg. Fall back
                # to the corresponding adjacent distance if it is available.
                absolute = total = None
            if total is not None and cumulative is not None:
                distance = max(0.0, total - cumulative)
            elif absolute is not None and previous is not None:
                distance = abs(absolute - previous)
            elif abs(rows[idx]["seq"] - rows[idx - step]["seq"]) == 1:
                distance = _parse_float(rows[max(idx, idx - step)]["dist_adjacent"])
            else:
                distance = None
            if total is None and cumulative is not None and distance is not None:
                total = cumulative + distance
                if not math.isfinite(total):
                    total = None
        previous, cumulative = absolute, total
        km = round(distance, 1) if distance is not None else None
        cum = round(total, 1) if total is not None else None
        result.append({
            "line": "" if idx == first else line,
            "station": names[idx], "short": names[idx][:1], "telecode": codes[idx],
            "km": km, "cum_km": cum, "cum_from_total": cum is not None,
            "raw_mileage": "0km" if idx == first else _mileage(km, cum),
        })
    return result


def _find_line(conn: sqlite3.Connection, name: str, start: str, end: str) -> dict | None:
    candidates = _line_candidates(conn, name)
    if not candidates:
        return None
    known = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_master'").fetchone():
        for line in dict.fromkeys([name, *candidates]):
            pair = conn.execute("SELECT from_station,to_station FROM line_master WHERE line=?", (line,)).fetchone()
            if pair and all(pair):
                known[line] = list(pair)
    station_code = _code_resolver(_station_codes(conn))
    partial = None
    for line in candidates:
        rows = conn.execute(
            "SELECT seq, station, telecode, dist_from_start, dist_adjacent, region "
            "FROM line_station WHERE line=? ORDER BY seq", (line,),
        ).fetchall()
        names = [str(row["station"] or "").strip() for row in rows]
        origins = {row["region"] == "osm" for row in rows}
        if not all(names) or len(origins) != 1 or any(not isinstance(r["seq"], int) for r in rows):
            continue
        codes = [station_code(station, row["telecode"]) for station, row in zip(names, rows)]
        first = _station_index(names, codes, start) if start else 0
        last = _station_index(names, codes, end) if end else len(rows) - 1
        if first is None or last is None:
            continue
        if first == last:
            if start and not end:
                last = 0
            elif end and not start:
                first = len(rows) - 1
            if first == last:
                continue

        # A community cache may cover only the first page, while an OSM alias
        # covers the whole route. Prefer complete coverage, never mix sources.
        termini = known.get(line) or known.get(name) or next(iter(known.values()), [])
        missing_terminus = not (start and end) and any(_station_index(names, codes, s) is None for s in termini)
        incomplete = missing_terminus or abs(rows[last]["seq"] - rows[first]["seq"]) != abs(last - first)
        route = _line_route(line, rows, names, codes, first, last)
        osm = True in origins
        result = {
            "line": line, "from_station": route[0]["station"], "to_station": route[-1]["station"],
            "stations": [row["station"] for row in route], "route": route,
            "source": "local_osm_dict" if osm else "local_jprailfan_dict",
            "mileage_basis": "osm_track_geometry" if osm else "passenger_tariff_route",
            "is_partial": incomplete, "known_endpoints": termini,
        }
        if not incomplete:
            return result
        if partial is None:
            partial = result
    return partial


def local_line_stations(
    line_name: str,
    from_station: str = "",
    to_station: str = "",
    *,
    db_path: Path | None = None,
) -> dict | None:
    """Query a named railway line. Every requested endpoint must be present."""
    name = (line_name or "").strip()
    if name in {"", "线", "铁路", "高铁", "高速线", "高速铁路"} or "%" in name or "_" in name:
        return None
    try:
        path = (db_path or _db_path()).resolve()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            return _find_line(conn, name, (from_station or "").strip(), (to_station or "").strip())
    except (OSError, sqlite3.Error):
        return None
