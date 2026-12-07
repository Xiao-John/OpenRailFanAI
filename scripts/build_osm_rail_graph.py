#!/usr/bin/env python3
"""Build national offline railway topology graph & line_station tables from an OSM .pbf
and write them into OpenRailFanAI's `dict.db`.

Memory-efficient 2-pass pyosmium scan (< 500 MB RAM even for 1.6 GB china-latest.osm.pbf):
  Pass 1: Collect railway ways (node refs only), railway stations, and route=railway relations.
  Pass 2: Resolve (lat, lon) ONLY for node IDs referenced by railway ways.
  Build : Snap all dict.db `g_stop` stations to track network (separating HSR & conventional),
          contract degree-2 intermediate track nodes, extract ordered `line_station` sequences,
          and write `rail_graph_node`, `rail_graph_edge`, and `line_station` into `dict.db`.

Usage:
    python3 scripts/build_osm_rail_graph.py /path/to/china-latest.osm.pbf backend/data/dict.db
"""
from __future__ import annotations

import collections
import datetime
import math
import sqlite3
import sys
import time
from pathlib import Path

import osmium

EARTH_R_KM = 6371.0088

FREIGHT_NAME_HINTS = ("专用线", "货线", "货运", "矿区", "港区", "煤运", "厂线")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R_KM * math.asin(min(1.0, math.sqrt(a)))


def norm_station_name(name: str) -> str:
    s = (name or "").strip()
    for suffix in ("火车站", "高铁站", "铁路站", "客运站", "站"):
        if len(s) > len(suffix) and s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    return s


def clean_line_name(name: str) -> str:
    s = (name or "").strip()
    # Strip trailing parenthetical English/notes if any
    if " / " in s:
        s = s.split(" / ")[0].strip()
    return s


def scan_pass1(pbf_path: Path) -> tuple[list[dict], list[dict], list[dict], set[int]]:
    """Pass 1 using C++ KeyFilter: skips 99.9% of non-railway OSM entities at native speed."""
    stations: list[dict] = []
    ways: list[dict] = []
    relations: list[dict] = []
    needed_nodes: set[int] = set()

    fp = osmium.FileProcessor(str(pbf_path)).with_filter(
        osmium.filter.KeyFilter("railway", "route")
    )
    for obj in fp:
        if obj.is_node():
            rw = obj.tags.get("railway")
            if rw not in ("station", "halt"):
                continue
            st_type = obj.tags.get("station", "")
            if st_type in ("subway", "light_rail", "monorail", "tram", "miniature"):
                continue
            if obj.tags.get("subway") == "yes" or obj.tags.get("light_rail") == "yes":
                continue
            name = obj.tags.get("name:zh") or obj.tags.get("name") or ""
            if not name or not obj.location.valid():
                continue
            stations.append(
                {
                    "osm_id": obj.id,
                    "name": name,
                    "norm": norm_station_name(name),
                    "lat": obj.location.lat,
                    "lon": obj.location.lon,
                }
            )
        elif obj.is_way():
            rw = obj.tags.get("railway")
            if rw not in ("rail", "narrow_gauge"):
                continue
            service = obj.tags.get("service", "")
            if service in ("yard", "siding", "spur"):
                continue
            usage = obj.tags.get("usage", "")
            if usage in ("industrial", "military", "tourism"):
                continue
            refs = [nr.ref for nr in obj.nodes]
            if len(refs) < 2:
                continue
            name = clean_line_name(obj.tags.get("name:zh") or obj.tags.get("name") or "")
            maxspeed_raw = obj.tags.get("maxspeed", "")
            maxspeed = 0
            try:
                maxspeed = int(str(maxspeed_raw).split()[0])
            except Exception:
                maxspeed = 0
            highspeed = (
                1
                if (
                    obj.tags.get("highspeed") == "yes"
                    or maxspeed >= 200
                    or "高速" in name
                    or "高铁" in name
                    or "客专" in name
                )
                else 0
            )
            is_freight = (
                1
                if (
                    usage == "freight"
                    or obj.tags.get("freight") == "only"
                    or (highspeed == 0 and any(h in name for h in FREIGHT_NAME_HINTS))
                )
                else 0
            )
            needed_nodes.update(refs)
            ways.append(
                {
                    "osm_id": obj.id,
                    "name": name,
                    "highspeed": highspeed,
                    "maxspeed": maxspeed,
                    "is_freight": is_freight,
                    "refs": refs,
                }
            )
        elif obj.is_relation():
            if obj.tags.get("type") != "route":
                continue
            if obj.tags.get("route") not in ("railway", "tracks"):
                continue
            name = clean_line_name(obj.tags.get("name:zh") or obj.tags.get("name") or "")
            if not name:
                continue
            way_ids = [m.ref for m in obj.members if m.type == "w"]
            if way_ids:
                relations.append({"osm_id": obj.id, "name": name, "way_ids": way_ids})

    return stations, ways, relations, needed_nodes


def scan_pass2_coords(pbf_path: Path, needed_nodes: set[int]) -> dict[int, tuple[float, float]]:
    """Pass 2 using C++ EntityFilter(NODE) + IdFilter: resolves only railway track node coords."""
    coords: dict[int, tuple[float, float]] = {}
    id_filter = osmium.filter.IdFilter(needed_nodes)
    fp = (
        osmium.FileProcessor(str(pbf_path))
        .with_filter(osmium.filter.EntityFilter(osmium.osm.NODE))
        .with_filter(id_filter)
    )
    for n in fp:
        if n.location.valid():
            coords[n.id] = (n.location.lat, n.location.lon)
    return coords


class SpatialGrid:
    def __init__(self, cell_deg: float = 0.025) -> None:
        self.cell = cell_deg
        self.buckets: dict[tuple[int, int], list[tuple[int, float, float]]] = collections.defaultdict(list)

    def _key(self, lat: float, lon: float) -> tuple[int, int]:
        return (int(math.floor(lat / self.cell)), int(math.floor(lon / self.cell)))

    def add(self, item_id: int, lat: float, lon: float) -> None:
        self.buckets[self._key(lat, lon)].append((item_id, lat, lon))

    def query_radius(self, lat: float, lon: float, radius_km: float) -> list[tuple[float, int]]:
        deg_pad = radius_km / 90.0
        steps = max(1, int(math.ceil(deg_pad / self.cell)))
        ck_lat, ck_lon = self._key(lat, lon)
        out: list[tuple[float, int]] = []
        for di in range(-steps, steps + 1):
            for dj in range(-steps, steps + 1):
                for item_id, ilat, ilon in self.buckets.get((ck_lat + di, ck_lon + dj), ()):
                    d = haversine_km(lat, lon, ilat, ilon)
                    if d <= radius_km:
                        out.append((d, item_id))
        out.sort(key=lambda x: x[0])
        return out


def contract_graph(
    adj: dict[int, list[tuple[int, float, str, int, int, int]]],
    keep_nodes: set[int],
) -> tuple[set[int], list[tuple[int, int, float, str, int, int, int]]]:
    """Contract all degree-2 non-station nodes whose two incident edges share identical attributes.

    `adj[u]` holds `(v, dist_km, line_name, highspeed, maxspeed, is_freight)`.
    Returns `(kept_node_ids, deduplicated_edges)`.
    """
    # Identify all nodes that MUST remain: stations, degree != 2, or attribute transition points
    pinned: set[int] = set(keep_nodes)
    for u, nbrs in adj.items():
        if u in pinned:
            continue
        if len(nbrs) != 2:
            pinned.add(u)
            continue
        (v1, _, ln1, hs1, ms1, fr1), (v2, _, ln2, hs2, ms2, fr2) = nbrs
        if v1 == v2 or (ln1, hs1, fr1) != (ln2, hs2, fr2):
            pinned.add(u)

    visited_half_edges: set[tuple[int, int]] = set()
    edges_out: list[tuple[int, int, float, str, int, int, int]] = []

    for u in pinned:
        for v, d0, ln, hs, ms, fr in adj.get(u, ()):
            if (u, v) in visited_half_edges:
                continue
            visited_half_edges.add((u, v))
            total_d = d0
            max_ms = ms
            prev = u
            cur = v
            while cur not in pinned:
                nbrs = adj[cur]
                nxt = nbrs[0] if nbrs[0][0] != prev else nbrs[1]
                nv, nd, _nln, _nhs, nms, _nfr = nxt
                visited_half_edges.add((cur, nv))
                visited_half_edges.add((nv, cur))
                total_d += nd
                if nms > max_ms:
                    max_ms = nms
                prev, cur = cur, nv
                if cur == u:
                    break
            visited_half_edges.add((cur, prev))
            a, b = (u, cur) if u < cur else (cur, u)
            if a != b:
                edges_out.append((a, b, round(total_d, 4), ln, hs, max_ms, fr))

    # Deduplicate parallel identical edges (e.g., double-track railways): keep shortest per (a, b, ln, hs, fr)
    best_edge: dict[tuple[int, int, str, int, int], tuple[float, int]] = {}
    for a, b, d, ln, hs, ms, fr in edges_out:
        key = (a, b, ln, hs, fr)
        prev_val = best_edge.get(key)
        if prev_val is None or d < prev_val[0]:
            best_edge[key] = (d, ms)

    final_edges = [(a, b, d, ln, hs, ms, fr) for (a, b, ln, hs, fr), (d, ms) in best_edge.items()]
    used_nodes: set[int] = set()
    for a, b, *_ in final_edges:
        used_nodes.add(a)
        used_nodes.add(b)
    return used_nodes, final_edges


def extract_line_stations(
    final_edges: list[tuple[int, int, float, str, int, int, int]],
    node_station: dict[int, str],
) -> dict[str, list[tuple[str, float]]]:
    """For each major named railway line, traverse its subgraph to extract ordered stations + km."""
    # Group edges by line_name
    line_adj: dict[str, dict[int, list[tuple[int, float]]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    # Also attach station hubs to the track nodes they connect to
    station_connectors: dict[int, list[tuple[int, str]]] = collections.defaultdict(list)
    for a, b, d, ln, _hs, _ms, _fr in final_edges:
        if not ln and d <= 0.25:
            if a in node_station:
                station_connectors[b].append((a, node_station[a]))
            if b in node_station:
                station_connectors[a].append((b, node_station[b]))
        elif ln:
            line_adj[ln][a].append((b, d))
            line_adj[ln][b].append((a, d))

    line_results: dict[str, list[tuple[str, float]]] = {}

    for line_name, ladj in line_adj.items():
        if not line_name or len(ladj) < 2:
            continue

        # Find the largest connected component of this line and its diameter endpoints via 2x BFS/Dijkstra
        visited_all: set[int] = set()
        best_comp_nodes: set[int] = set()
        for start in ladj:
            if start in visited_all:
                continue
            comp: set[int] = set()
            q = collections.deque([start])
            comp.add(start)
            while q:
                u = q.popleft()
                for v, _ in ladj[u]:
                    if v not in comp:
                        comp.add(v)
                        q.append(v)
            visited_all.update(comp)
            if len(comp) > len(best_comp_nodes):
                best_comp_nodes = comp

        if len(best_comp_nodes) < 2:
            continue

        def farthest(src: int) -> tuple[int, dict[int, float], dict[int, int]]:
            import heapq as _hq

            dist = {src: 0.0}
            parent: dict[int, int] = {}
            pq = [(0.0, src)]
            far_node, far_d = src, 0.0
            while pq:
                d, u = _hq.heappop(pq)
                if d > dist[u]:
                    continue
                if d > far_d:
                    far_d, far_node = d, u
                for v, w in ladj[u]:
                    if v not in best_comp_nodes:
                        continue
                    nd = d + w
                    if nd < dist.get(v, 1e18):
                        dist[v] = nd
                        parent[v] = u
                        _hq.heappush(pq, (nd, v))
            return far_node, dist, parent

        seed = next(iter(best_comp_nodes))
        end_a, _, _ = farthest(seed)
        end_b, dist_a, parent_a = farthest(end_a)

        # Reconstruct main trunk path end_a -> end_b
        path: list[int] = []
        cur = end_b
        while cur != end_a:
            path.append(cur)
            cur = parent_a[cur]
        path.append(end_a)
        path.reverse()

        seen_st: set[str] = set()
        ordered: list[tuple[str, float]] = []
        for nid in path:
            d_km = dist_a[nid]
            # Check if nid itself is a station or connected to station hubs
            st_cands: list[str] = []
            if nid in node_station:
                st_cands.append(node_station[nid])
            for _hub, st_name in station_connectors.get(nid, ()):
                st_cands.append(st_name)
            for st_name in st_cands:
                if st_name not in seen_st:
                    seen_st.add(st_name)
                    ordered.append((st_name, round(d_km, 1)))

        if len(ordered) >= 3:
            # Normalize start distance to 0.0
            d0 = ordered[0][1]
            line_results[line_name] = [(st, round(d - d0, 1)) for st, d in ordered]

    return line_results


def main() -> None:
    if len(sys.argv) < 3:
        print("Usage: build_osm_rail_graph.py <china-latest.osm.pbf> <dict.db>")
        sys.exit(1)

    pbf_path = Path(sys.argv[1])
    db_path = Path(sys.argv[2])
    if not pbf_path.exists():
        print(f"ERROR: PBF not found: {pbf_path}")
        sys.exit(1)
    if not db_path.exists():
        print(f"ERROR: dict.db not found: {db_path}")
        sys.exit(1)

    t0 = time.time()
    print(f"[1/6] Pass 1 scanning {pbf_path.name} ({pbf_path.stat().st_size / 1e6:.1f} MB) with C++ KeyFilter...")
    stations, ways, relations, needed_nodes = scan_pass1(pbf_path)
    print(
        f"      Pass 1 done in {time.time() - t0:.1f}s | ways={len(ways):,}, "
        f"needed_nodes={len(needed_nodes):,}, osm_stations={len(stations):,}, "
        f"relations={len(relations):,}"
    )

    t1 = time.time()
    print("[2/6] Pass 2 resolving railway track node coordinates with C++ IdFilter...")
    coords = scan_pass2_coords(pbf_path, needed_nodes)
    print(f"      Pass 2 done in {time.time() - t1:.1f}s | resolved_coords={len(coords):,}")

    # Free needed_nodes set immediately
    needed_nodes.clear()

    # Map way_id -> relation line name (fallback when way has no name)
    way_rel_name: dict[int, str] = {}
    for rel in relations:
        for wid in rel["way_ids"]:
            way_rel_name.setdefault(wid, rel["name"])

    t2 = time.time()
    print("[3/6] Building raw rail graph & spatial indices (HSR vs conventional)...")
    adj: dict[int, list[tuple[int, float, str, int, int, int]]] = collections.defaultdict(list)
    hsr_nodes: set[int] = set()
    conv_nodes: set[int] = set()
    total_km = 0.0

    for w in ways:
        ln = w["name"] or way_rel_name.get(w["osm_id"], "")
        hs = w["highspeed"]
        ms = w["maxspeed"]
        fr = w["is_freight"]
        refs = w["refs"]
        for i in range(len(refs) - 1):
            u, v = refs[i], refs[i + 1]
            if u == v or u not in coords or v not in coords:
                continue
            ulat, ulon = coords[u]
            vlat, vlon = coords[v]
            d = haversine_km(ulat, ulon, vlat, vlon)
            if d > 50.0:
                continue  # Guard against broken OSM geometry jumps
            adj[u].append((v, d, ln, hs, ms, fr))
            adj[v].append((u, d, ln, hs, ms, fr))
            total_km += d
            if hs:
                hsr_nodes.add(u)
                hsr_nodes.add(v)
            else:
                conv_nodes.add(u)
                conv_nodes.add(v)

    hsr_grid = SpatialGrid(cell_deg=0.025)
    for nid in hsr_nodes:
        lat, lon = coords[nid]
        hsr_grid.add(nid, lat, lon)

    conv_grid = SpatialGrid(cell_deg=0.025)
    for nid in conv_nodes:
        lat, lon = coords[nid]
        conv_grid.add(nid, lat, lon)

    print(
        f"      Raw graph built in {time.time() - t2:.1f}s | nodes={len(adj):,}, "
        f"total_track_km={total_km:,.0f} km (hsr_nodes={len(hsr_nodes):,}, conv_nodes={len(conv_nodes):,})"
    )

    t3 = time.time()
    print("[4/6] Aligning dict.db g_stop stations & snapping to rail graph...")
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    gtfs_stops = conn.execute("SELECT stop_id, name, lat, lon FROM g_stop WHERE lat IS NOT NULL AND lon IS NOT NULL").fetchall()

    # Load any existing telecodes from station_profile
    telecodes: dict[str, str] = {}
    for r in conn.execute("SELECT station, telecode FROM station_profile WHERE telecode IS NOT NULL"):
        telecodes[r["station"]] = r["telecode"]

    osm_by_norm: dict[str, list[dict]] = collections.defaultdict(list)
    for st in stations:
        osm_by_norm[st["norm"]].append(st)

    keep_nodes: set[int] = set()
    node_station: dict[int, str] = {}
    hub_coords: dict[int, tuple[float, float]] = {}
    matched_osm = 0
    snapped = 0

    for idx, gs in enumerate(gtfs_stops, start=1):
        st_name = str(gs["name"]).strip()
        st_norm = norm_station_name(st_name)
        glat, glon = float(gs["lat"]), float(gs["lon"])

        best_osm = None
        best_d = 999.0
        for cand in osm_by_norm.get(st_norm, ()):
            d = haversine_km(glat, glon, cand["lat"], cand["lon"])
            if d < best_d and d <= 5.0:
                best_d = d
                best_osm = cand

        if best_osm is not None:
            matched_osm += 1
            slat, slon = best_osm["lat"], best_osm["lon"]
        else:
            slat, slon = glat, glon

        # Snap to nearest HSR track nodes AND nearest conventional track nodes separately
        near_hsr = hsr_grid.query_radius(slat, slon, 0.45)[:4]
        near_conv = conv_grid.query_radius(slat, slon, 0.45)[:4]
        if not near_hsr and not near_conv:
            near_hsr = hsr_grid.query_radius(slat, slon, 1.5)[:2]
            near_conv = conv_grid.query_radius(slat, slon, 1.5)[:2]

        if near_hsr or near_conv:
            snapped += 1
            hub = -idx
            keep_nodes.add(hub)
            node_station[hub] = st_name
            hub_coords[hub] = (slat, slon)
            for d, nid in near_hsr:
                w = round(max(0.01, min(0.20, d * 0.1)), 4)
                adj[hub].append((nid, w, "", 1, 0, 0))
                adj[nid].append((hub, w, "", 1, 0, 0))
                keep_nodes.add(nid)
            for d, nid in near_conv:
                w = round(max(0.01, min(0.20, d * 0.1)), 4)
                adj[hub].append((nid, w, "", 0, 0, 0))
                adj[nid].append((hub, w, "", 0, 0, 0))
                keep_nodes.add(nid)

    print(
        f"      Aligned in {time.time() - t3:.1f}s | g_stop={len(gtfs_stops):,}, "
        f"osm_name_matched={matched_osm:,} ({matched_osm / max(1, len(gtfs_stops)) * 100:.1f}%), "
        f"snapped={snapped:,} ({snapped / max(1, len(gtfs_stops)) * 100:.1f}%)"
    )

    t4 = time.time()
    print("[5/6] Contracting degree-2 track nodes & extracting line_station sequences...")
    used_nodes, final_edges = contract_graph(adj, keep_nodes)
    print(
        f"      Contracted in {time.time() - t4:.1f}s | nodes: {len(adj):,} -> {len(used_nodes):,}, "
        f"edges: {len(final_edges):,}"
    )

    line_stations_map = extract_line_stations(final_edges, node_station)
    print(f"      Extracted ordered station lists for {len(line_stations_map):,} named railway lines")

    t5 = time.time()
    print(f"[6/6] Writing rail_graph_* and line_station into {db_path}...")
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS rail_graph_node (
            node_id  INTEGER PRIMARY KEY,
            lat      REAL NOT NULL,
            lon      REAL NOT NULL,
            station  TEXT,
            telecode TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_rail_graph_node_station ON rail_graph_node(station);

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
    )

    with conn:
        conn.execute("DELETE FROM rail_graph_node")
        conn.execute("DELETE FROM rail_graph_edge")

        node_rows = []
        for nid in used_nodes:
            if nid in hub_coords:
                lat, lon = hub_coords[nid]
            else:
                lat, lon = coords[nid]
            st = node_station.get(nid)
            tc = telecodes.get(st, "") if st else ""
            node_rows.append((nid, round(lat, 6), round(lon, 6), st, tc or None))

        conn.executemany(
            "INSERT INTO rail_graph_node(node_id, lat, lon, station, telecode) VALUES (?, ?, ?, ?, ?)",
            node_rows,
        )
        conn.executemany(
            "INSERT INTO rail_graph_edge(u, v, dist_km, line_name, highspeed, maxspeed, is_freight) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            final_edges,
        )

        # Populate line_station for lines not already cached from jprailfan (preserve existing jprailfan rows)
        existing_jp_lines = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT line FROM line_station WHERE region IS NULL OR region != 'osm'"
            ).fetchall()
        }
        # Clear previous OSM-generated rows so rebuilds are idempotent
        conn.execute("DELETE FROM line_station WHERE region = 'osm'")

        ls_rows = []
        inserted_lines = 0
        for lname, st_list in line_stations_map.items():
            if lname in existing_jp_lines:
                continue
            inserted_lines += 1
            prev_km = 0.0
            for seq, (st_name, d_km) in enumerate(st_list, start=1):
                adj_km = round(max(0.0, d_km - prev_km), 1) if seq > 1 else 0.0
                prev_km = d_km
                ls_rows.append(
                    (
                        lname,
                        seq,
                        st_name,
                        None,
                        telecodes.get(st_name) or None,
                        None,
                        None,
                        "osm",
                        str(d_km),
                        str(adj_km),
                        None,
                        None,
                        None,
                        0,
                        now_iso,
                    )
                )

        conn.executemany(
            "INSERT OR REPLACE INTO line_station("
            "line, seq, station, pinyin, telecode, tmjs_no, bureau, region, "
            "dist_from_start, dist_adjacent, is_settlement, settlement_lines, "
            "restriction, is_connector, fetched_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ls_rows,
        )

        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            ("osm_rail_graph_built_at", now_iso),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            ("osm_rail_graph_source", pbf_path.name),
        )

    conn.execute("VACUUM")
    conn.close()
    print(
        f"      Wrote {len(node_rows):,} nodes, {len(final_edges):,} edges, "
        f"{len(ls_rows):,} line_station rows ({inserted_lines:,} lines) in {time.time() - t5:.1f}s"
    )
    print(f"      Final dict.db size: {db_path.stat().st_size / 1e6:.2f} MB | Total elapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
