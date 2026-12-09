"""Local offline national railway topology graph (sourced from OpenStreetMap PBF + GTFS).

Provides millisecond-level offline shortest-route calculation and local line-station
lookups without depending on external scraping endpoints.
"""
from __future__ import annotations

import collections
import heapq
import logging
import os
import sqlite3
import threading
from pathlib import Path

from app.config import get_settings

_log = logging.getLogger("railfan.rail_graph")

TABLES = ("rail_graph_node", "rail_graph_edge")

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


def _norm_station(name: str) -> str:
    s = (name or "").strip()
    for suffix in ("火车站", "高铁站", "铁路站", "客运站", "站"):
        if len(s) > len(suffix) and s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    return s


def _telecode_lookup() -> dict[str, str]:
    """Best-effort station -> 3-letter telecode map from local 12306 dictionary."""
    try:
        from app.tools import _rt12306 as rt

        stations = rt.all_stations()
        out: dict[str, str] = {}
        for name, info in stations.items():
            code = (info.get("code") or info.get("telecode") or "").strip().upper()
            if len(code) == 3 and code.isalpha():
                out[name] = code
                out[_norm_station(name)] = code
        return out
    except Exception:  # noqa: BLE001
        return {}


class _LoadedGraph:
    __slots__ = ("adj", "station_nodes", "node_station", "node_telecode", "node_count", "edge_count")

    def __init__(self) -> None:
        # adj[u] = [(v, dist_km, line_name, highspeed, is_freight), ...]
        self.adj: dict[int, list[tuple[int, float, str, int, int]]] = collections.defaultdict(list)
        self.station_nodes: dict[str, int] = {}
        self.node_station: dict[int, str] = {}
        self.node_telecode: dict[int, str] = {}
        self.node_count = 0
        self.edge_count = 0


def _db_path() -> Path:
    from app.data import dict as dict_mod

    return dict_mod.db_path()


def invalidate_cache() -> None:
    global _CACHE_KEY, _GRAPH
    with _LOCK:
        _CACHE_KEY = None
        _GRAPH = None


def _load_graph(db_path: Path | None = None) -> _LoadedGraph | None:
    global _CACHE_KEY, _GRAPH
    path = db_path or _db_path()
    if not path.exists():
        return None
    try:
        st = os.stat(path)
        wal=path.with_name(path.name+'-wal')
        try:
            w=wal.stat();wal_stamp=(w.st_mtime_ns,w.st_size)
        except FileNotFoundError:
            wal_stamp=None
        key = (str(path.resolve()), st.st_ino, st.st_mtime_ns, st.st_size, wal_stamp)
    except OSError:
        return None

    with _LOCK:
        if _GRAPH is not None and _CACHE_KEY == key:
            return _GRAPH

        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error:
            return None
        try:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rail_graph_edge'"
            ).fetchone()
            if not has_table:
                return None

            g = _LoadedGraph()
            tc_map = _telecode_lookup()
            for node_id, station, telecode in conn.execute(
                "SELECT node_id, station, telecode FROM rail_graph_node"
            ):
                g.node_count += 1
                if station:
                    g.node_station[node_id] = station
                    g.station_nodes[station] = node_id
                    norm = _norm_station(station)
                    g.station_nodes.setdefault(norm, node_id)
                    tc = (telecode or "").strip().upper() or tc_map.get(station) or tc_map.get(norm) or ""
                    if tc:
                        g.node_telecode[node_id] = tc

            for u, v, dist_km, line_name, highspeed, is_freight in conn.execute(
                "SELECT u, v, dist_km, line_name, highspeed, is_freight FROM rail_graph_edge"
            ):
                g.edge_count += 1
                d = float(dist_km)
                ln = line_name or ""
                hs = int(highspeed or 0)
                fr = int(is_freight or 0)
                g.adj[u].append((v, d, ln, hs, fr))
                g.adj[v].append((u, d, ln, hs, fr))
        except sqlite3.Error as exc:
            _log.warning("rail_graph load failed: %s", exc)
            return None
        finally:
            conn.close()

        if g.edge_count == 0 or not g.station_nodes:
            return None

        _GRAPH = g
        _CACHE_KEY = key
        _log.info(
            "rail_graph loaded: %d nodes (%d stations), %d edges",
            g.node_count,
            len(g.node_station),
            g.edge_count,
        )
        return g


def _resolve_station_node(g: _LoadedGraph, name: str) -> tuple[int, str] | None:
    raw = (name or "").strip()
    if not raw:
        return None
    nid = g.station_nodes.get(raw)
    if nid is not None:
        return nid, g.node_station[nid]
    norm = _norm_station(raw)
    nid = g.station_nodes.get(norm)
    if nid is not None:
        return nid, g.node_station[nid]
    return None


def _fmt_km_int(v: float) -> str:
    r = round(v)
    return f"{r}km"


def shortest_route(
    from_station: str,
    to_station: str,
    *,
    prefer_highspeed: bool = False,
    db_path: Path | None = None,
) -> dict | None:
    """Compute offline shortest railway route between two stations.

    Returns a dict compatible with `RailLineTool` (`rows`, `lines`, `total_km`,
    `from_station`, `to_station`), or `None` if unavailable/unreachable.
    """
    g = _load_graph(db_path)
    if g is None:
        return None

    src_resolved = _resolve_station_node(g, from_station)
    dst_resolved = _resolve_station_node(g, to_station)
    if not src_resolved or not dst_resolved:
        return None

    src_id, src_name = src_resolved
    dst_id, dst_name = dst_resolved
    if src_id == dst_id:
        return None

    # Include the last named line: arrivals on different lines can pay different
    # penalties on the next edge, even at the same node and track class.
    # Adding modest penalties prevents jumping onto freight spurs or hopping off trunk lines.
    State = tuple[int, int, str]  # node, track class (-1=init, 0=conv, 1=hsr), last line
    start_state: State = (src_id, -1, "")
    best_cost: dict[State, float] = {start_state: 0.0}
    prev: dict[State, tuple[State, float, str, int]] = {}
    pq: list[tuple[float, float, int, int, str]] = [(0.0, 0.0, src_id, -1, "")]

    goal_state: State | None = None

    while pq:
        cost, real_km, u, u_cls, u_line = heapq.heappop(pq)
        state = (u, u_cls, u_line)
        if cost > best_cost.get(state, 1e18):
            continue
        if u == dst_id:
            goal_state = state
            break

        for v, dist_km, line_name, hs, is_freight in g.adj.get(u, ()):
            # Virtual station hub connectors have empty line_name and tiny dist_km
            is_connector = (not line_name) and (dist_km <= 0.25) and (u in g.node_station or v in g.node_station)
            v_cls = u_cls if is_connector else hs

            step_cost = dist_km
            if is_freight:
                # Strongly avoid freight-only branches unless no passenger track exists
                step_cost = dist_km * 4.0 + 35.0
            elif prefer_highspeed and not is_connector and hs == 0:
                step_cost = dist_km * 1.25

            # Penalize switching between HSR and conventional mid-journey
            if u_cls != -1 and v_cls != -1 and v_cls != u_cls:
                step_cost += 12.0

            # Small penalty for line-name switch to keep trunk routes clean
            if u_line and line_name and line_name != u_line:
                step_cost += 3.0

            next_line = line_name if line_name else u_line
            ncost = cost + step_cost
            nstate = (v, v_cls, next_line)
            if ncost < best_cost.get(nstate, 1e18):
                best_cost[nstate] = ncost
                prev[nstate] = (state, dist_km, line_name, hs)
                heapq.heappush(pq, (ncost, real_km + dist_km, v, v_cls, next_line))

    if goal_state is None:
        return None

    # Reconstruct raw edge sequence: list of (u_node, v_node, dist_km, line_name)
    edges: list[tuple[int, int, float, str]] = []
    cur = goal_state
    while cur != start_state:
        p_state, d_km, ln, _hs = prev[cur]
        edges.append((p_state[0], cur[0], d_km, ln))
        cur = p_state
    edges.reverse()

    # Aggregate into station-to-station rows matching RailLineTool's contract
    rows: list[dict] = [
        {
            "line": "",
            "station": src_name,
            "short": src_name[:1],
            "telecode": g.node_telecode.get(src_id, ""),
            "km": 0.0,
            "cum_km": 0.0,
            "cum_from_total": True,
            "raw_mileage": "0km",
        }
    ]

    seg_km = 0.0
    cum_km = 0.0
    seg_line_km: dict[str, float] = collections.defaultdict(float)
    last_known_line = ""

    for _u, v, d_km, ln in edges:
        seg_km += d_km
        cum_km += d_km
        if ln:
            seg_line_km[ln] += d_km
            last_known_line = ln

        if v in g.node_station and v != src_id:
            st_name = g.node_station[v]
            # Pick the dominant named line on this station-to-station segment
            if seg_line_km:
                dom_line = max(seg_line_km.items(), key=lambda x: x[1])[0]
            else:
                dom_line = last_known_line

            # Skip ultra-short virtual duplicate hops (< 0.3 km) unless it's the final destination
            if seg_km < 0.3 and v != dst_id:
                continue

            km_r = round(seg_km, 1)
            cum_r = round(cum_km, 1)
            rows.append(
                {
                    "line": dom_line,
                    "station": st_name,
                    "short": st_name[:1],
                    "telecode": g.node_telecode.get(v, ""),
                    "km": km_r,
                    "cum_km": cum_r,
                    "cum_from_total": True,
                    "raw_mileage": f"{_fmt_km_int(km_r)}/总{_fmt_km_int(cum_r)}",
                }
            )
            seg_km = 0.0
            seg_line_km.clear()

    if len(rows) < 2:
        return None

    # Deduplicate consecutive identical line names
    lines: list[str] = []
    for r in rows:
        if r["line"] and (not lines or lines[-1] != r["line"]):
            lines.append(r["line"])

    return {
        "from_station": src_name,
        "to_station": dst_name,
        "total_km": rows[-1]["cum_km"],
        "lines": lines,
        "route": rows,
    }


def _parse_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip().rstrip("kmKM")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def local_line_stations(
    line_name: str,
    from_station: str = "",
    to_station: str = "",
    *,
    db_path: Path | None = None,
) -> dict | None:
    """Query ordered station list & mileage for a named railway line from local dict.db."""
    path = db_path or _db_path()
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return None

    try:
        candidates = [line_name.strip()]
        if not line_name.endswith("线"):
            candidates.append(line_name + "线")
        if line_name.endswith("高铁"):
            candidates.append(line_name[:-2] + "高速线")
            candidates.append(line_name[:-2] + "高速铁路")
        if line_name.endswith("高速线"):
            candidates.append(line_name[:-3] + "高铁")

        resolved_line = ""
        db_rows = []
        for cand in candidates:
            rows = conn.execute(
                "SELECT seq, station, telecode, dist_from_start, dist_adjacent "
                "FROM line_station WHERE line = ? ORDER BY seq",
                (cand,),
            ).fetchall()
            if rows:
                resolved_line = cand
                db_rows = rows
                break

        if not db_rows:
            # Fuzzy substring fallback if exact match misses (e.g. "沪昆高铁" -> "沪昆高速线")
            like_row = conn.execute(
                "SELECT line, COUNT(*) AS cnt FROM line_station "
                "WHERE line LIKE ? GROUP BY line ORDER BY cnt DESC LIMIT 1",
                (f"%{line_name.rstrip('线')}%",),
            ).fetchone()
            if like_row:
                resolved_line = like_row["line"]
                db_rows = conn.execute(
                    "SELECT seq, station, telecode, dist_from_start, dist_adjacent "
                    "FROM line_station WHERE line = ? ORDER BY seq",
                    (resolved_line,),
                ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()

    if not db_rows:
        return None

    all_stations = [str(r["station"]).strip() for r in db_rows if r["station"]]
    if not all_stations:
        return None

    # Optional slice between from_station and to_station
    start_idx = 0
    end_idx = len(db_rows) - 1
    if from_station:
        fn = _norm_station(from_station)
        for i, r in enumerate(db_rows):
            if _norm_station(r["station"] or "") == fn:
                start_idx = i
                break
    if to_station:
        tn = _norm_station(to_station)
        for i, r in enumerate(db_rows):
            if _norm_station(r["station"] or "") == tn:
                end_idx = i
                break

    if start_idx <= end_idx:
        sliced = list(db_rows[start_idx : end_idx + 1])
    else:
        sliced = list(reversed(db_rows[end_idx : start_idx + 1]))

    tc_map = _telecode_lookup()
    base_dist = _parse_float(sliced[0]["dist_from_start"]) if sliced else 0.0
    if base_dist is None:
        base_dist = 0.0

    route_rows: list[dict] = []
    prev_cum = 0.0
    for idx, r in enumerate(sliced):
        st = str(r["station"]).strip()
        d_abs = _parse_float(r["dist_from_start"])
        cum = round(abs(d_abs - base_dist), 1) if d_abs is not None else round(prev_cum, 1)
        seg = round(abs(cum - prev_cum), 1) if idx > 0 else 0.0
        prev_cum = cum
        tc = (r["telecode"] or "").strip().upper() or tc_map.get(st) or tc_map.get(_norm_station(st)) or ""
        route_rows.append(
            {
                "line": "" if idx == 0 else resolved_line,
                "station": st,
                "short": st[:1],
                "telecode": tc,
                "km": seg,
                "cum_km": cum,
                "cum_from_total": True,
                "raw_mileage": "0km" if idx == 0 else f"{_fmt_km_int(seg)}/总{_fmt_km_int(cum)}",
            }
        )

    return {
        "line": resolved_line,
        "from_station": route_rows[0]["station"],
        "to_station": route_rows[-1]["station"],
        "stations": [r["station"] for r in route_rows],
        "route": route_rows,
    }
