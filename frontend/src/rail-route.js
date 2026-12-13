// The sketch uses only the bounded, ordered graph supplied by the route card.
// Never request map tiles or infer a missing vertex from a station name.
import { renderRouteSpots } from "./route-spots.js";
import { normalizeRailRoute } from "./display-result.js";

const WIDTH = 320;
const HEIGHT = 148;
const PAD = 18;
const SOURCE_NAMES = new Map([
  ["local://dict.db/rail_graph", "本地轨网"],
  ["local://dict.db/line_station", "本地线路库"],
]);

export function projectRailRoute(points) {
  if (points.length < 2) return [];
  const lat = points.map(p => p[0]);
  const lon = points.map(p => p[1]);
  const north = Math.max(...lat), south = Math.min(...lat);
  const east = Math.max(...lon), west = Math.min(...lon);
  const midLat = (north + south) / 2, midLon = (east + west) / 2;
  const ratio = Math.cos(midLat * Math.PI / 180);
  const scale = Math.min((WIDTH - 2 * PAD) / ((east - west) * ratio), (HEIGHT - 2 * PAD) / (north - south));
  if (!Number.isFinite(scale) || scale <= 0) return [];
  return points.map(([y, x]) => [WIDTH / 2 + (x - midLon) * ratio * scale, HEIGHT / 2 + (midLat - y) * scale]);
}

function svgElement(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

function diagram(data, el) {
  const stops = data.markers;
  const points = projectRailRoute(data.geometry);
  if (points.length < 2 || stops.length < 2) return null;
  const panel = el("div", "route-diagram");
  const heading = el("div", "route-diagram-heading");
  heading.append(el("span", "", "轨网示意"), el("span", "", "北 ↑"));
  const chart = svgElement("svg", { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, role: "img", "aria-label": "轨网走向示意，北朝上" });
  chart.appendChild(svgElement("polyline", {
    points: points.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(" "),
    fill: "none", stroke: "var(--accent)", "stroke-width": 3, "stroke-linecap": "round", "stroke-linejoin": "round",
  }));
  const last = stops.length - 1;
  stops.forEach((m, i) => {
    const [cx, cy] = points[m.index];
    chart.appendChild(svgElement("circle", {
      cx, cy, r: m.via || !i || i === last ? 4 : 1.8,
      fill: "var(--surface)", stroke: m.via ? "var(--positive)" : "var(--accent)", "stroke-width": 2,
    }));
  });
  const overlay = svgElement("g", {});
  chart.appendChild(overlay);
  const controls = el("div", "route-navigator");
  const previous = el("button", "", "‹"), next = el("button", "", "›");
  previous.type = next.type = "button";
  previous.setAttribute("aria-label", "上一站");
  next.setAttribute("aria-label", "下一站");
  const current = el("span", "route-now");
  current.setAttribute("aria-live", "polite");
  const mileage = el("span", "route-now-km");
  controls.append(previous, current, mileage, next);
  let active = 0;

  function select(index) {
    active = Math.min(last, Math.max(index, 0));
    const stop = stops[active];
    const [cx, cy] = points[stop.index];
    overlay.replaceChildren(svgElement("circle", {
      cx, cy, r: 6, stroke: "var(--surface)", "stroke-width": 2.5,
      fill: stop.via ? "var(--positive)" : "var(--accent)",
    }));
    const important = [...new Set([active, 0, last, ...stops.flatMap((m, i) => m.via ? [i] : [])])];
    const labels = [];
    for (const i of important) {
      const m = stops[i];
      const [x, y] = points[m.index];
      const label = m.station;
      if (label.length > 10 || labels.some(l => l.label === label)) continue;
      const width = label.length * 16 + 6; // reserve room for narrow-screen type
      const left = x - width - 11, right = x + 11;
      const positions = x < WIDTH / 2 ? [left, right] : [right, left];
      const start = positions.find(px => px >= 0 && px + width <= WIDTH &&
        labels.every(l => Math.abs(y - l.y) > 21 || px > l.end || px + width < l.start) &&
        important.every(j => {
          const [mx, my] = points[stops[j].index];
          return Math.abs(my - y) > 15 || mx < px - 7 || mx > px + width + 7;
        }));
      if (start == null) continue;
      labels.push({ start, end: start + width, label, y });
      const text = svgElement("text", {
        x: start < x ? start + width - 3 : start + 3, y: y + 4,
        "text-anchor": start < x ? "end" : "start",
      });
      text.textContent = label;
      overlay.appendChild(text);
    }
    const role = active === 0 ? "起点" : active === last ? "终点" : stop.via ? "经由" : "途经";
    current.textContent = `${role} · ${stop.station}${stop.telecode ? " " + stop.telecode : ""}`;
    mileage.textContent = stop.cumulative == null ? "" : `累计 ${stop.cumulative} km`;
    previous.disabled = active === 0;
    next.disabled = active === last;
  }
  previous.addEventListener("click", () => select(active - 1));
  next.addEventListener("click", () => select(active + 1));
  chart.addEventListener("click", event => {
    const transform = chart.getScreenCTM();
    if (!transform) return;
    const tap = new DOMPoint(event.clientX, event.clientY).matrixTransform(transform.inverse());
    const distances = stops.map(m => Math.hypot(points[m.index][0] - tap.x, points[m.index][1] - tap.y));
    select(distances.indexOf(Math.min(...distances)));
  });
  select(stops.findIndex(stop => stop.via));
  panel.append(heading, chart, controls);
  return panel;
}

const trackColors = new Map([["baseline", "var(--accent)"], ["alternative", "var(--warning)"], ["shared", "var(--positive)"]]);

function compareDiagram(pieces, el) {
  if (!Array.isArray(pieces) || !pieces.length || pieces.length > 128 || pieces[0]?.role === "alternative") return null;
  const all = [];
  for (const piece of pieces) {
    if (!trackColors.has(piece?.role) || !Array.isArray(piece.points) || piece.points.length < 2 ||
        piece.points.length > 256 || all.length + piece.points.length > 640 ||
        !piece.points.every(p => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite) &&
          Math.abs(p[0]) <= 90 && Math.abs(p[1]) <= 180)) return null;
    all.push(...piece.points);
  }
  const points = projectRailRoute(all);
  if (!points.length) return null;
  const panel = el("div", "route-diagram route-comparison-map");
  const head = el("div", "route-diagram-heading");
  head.append(el("span", "", "轨道对比示意"), el("span", "", "北 ↑"));
  const svg = svgElement("svg", {viewBox: "0 0 320 148", role: "img", "aria-label": "所选方案与最短径路的共用和分离区段"});
  let cursor = 0;
  let end;
  for (const piece of pieces) {
    const path = points.slice(cursor, cursor + piece.points.length);
    cursor += piece.points.length;
    if (piece.role !== "alternative") end = path[path.length - 1];
    svg.appendChild(svgElement("polyline", {
      points: path.map(([x, y]) => x.toFixed(2) + "," + y.toFixed(2)).join(" "), fill: "none",
      stroke: trackColors.get(piece.role), "stroke-width": piece.role === "alternative" ? 2.5 : 3.5,
      "stroke-linejoin": "round", "stroke-linecap": "round",
      ...(piece.role === "alternative" ? {"stroke-dasharray": "5 5"} : {}),
    }));
  }
  [points[0], end].forEach(([cx, cy], i) => svg.appendChild(svgElement("circle", {
    cx, cy, r: 4, fill: i ? "var(--accent)" : "var(--surface)", stroke: i ? "var(--surface)" : "var(--accent)", "stroke-width": 2,
  })));
  const key = el("div", "route-diagram-heading");
  key.append(el("span", "route-shared", "━ 共用"), el("span", "route-baseline", "━ 最短"), el("span", "route-alternative", "┅ 所选"));
  panel.append(head, svg, key);
  return panel;
}

function comparison(result, helpers) {
  const { el } = helpers;
  const card = el("section", "rail-comparison");
  const summary = el("div", "schedule-card rail-route-card");
  summary.appendChild(el("strong", "", (result.from_station || "起点") + " → " + (result.to_station || "终点") + " · 径路对比"));
  const raw = result.options;
  if (!Array.isArray(raw) || raw.length < 2 || raw.length > 3 || raw.some(o => !o || typeof o !== "object")) {
    summary.appendChild(el("div", "error-box", result.message || "没有取得可对比的方案。"));
    card.appendChild(summary);
    return card;
  }
  const routes = raw.map(normalizeRailRoute);
  const comparable = routes.map((r, i) => i > 0 && r.from_station === routes[0].from_station &&
    r.to_station === routes[0].to_station && [0, i].every(j => raw[j].mileage_basis === "osm_track_geometry" &&
      routes[j].status === "success" && !raw[j].is_partial && !routes[j].approximate && routes[j].total_distance_km != null));
  const info = el("div", "comparison-detail");
  info.setAttribute("aria-live", "polite");
  const details = el("div", "comparison-route");
  const buttons = raw.map((row, i) => {
    const route = routes[i];
    const button = el("button", "comparison-choice");
    button.type = "button";
    const left = el("span", "");
    const right = el("span", "");
    left.append(el("strong", "", row.label || route.mode_label), el("small", "",
      route.error ? "未取得径路" : [route.mileage_label, route.stations.length + " 站"].filter(Boolean).join(" · ")));
    const delta = comparable[i] && Number.isFinite(row.delta_km) ?
      (row.delta_km === 0 ? "同里程" : (row.delta_km > 0 ? "+" : "") + row.delta_km + " km") : "单独列示";
    right.append(el("strong", "", route.total_distance_km == null ? "—" : route.total_distance_km + " km"),
      el("small", "", i ? delta : "基准"));
    button.append(left, right);
    button.addEventListener("click", () => select(i));
    return button;
  });
  function select(index) {
    buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(index === i)));
    const choice = raw[index];
    info.replaceChildren();
    if (comparable[index]) {
      const chart = compareDiagram(choice.overlay, el);
      if (chart) info.appendChild(chart);
      if (Number.isFinite(choice.shared_km) && choice.shared_km >= 0) {
        info.appendChild(el("div", "route-via", "同向共用轨道 " + choice.shared_km + " km"));
      }
    }
    if (choice.difference_note) info.appendChild(el("div", "schedule-note", choice.difference_note));
    details.replaceChildren(singleRoute(choice, helpers));
  }
  summary.append(...buttons, info);
  card.append(summary, details);
  const initial = routes.findIndex((r, i) => i > 0 && !r.error && r.stations.length);
  select(Math.max(initial, 0));
  return card;
}

export function renderRailRouteCard(result, helpers) {
  return result?.mode === "compare" ? comparison(result, helpers) : singleRoute(result, helpers);
}

function singleRoute(result, { el, appendCardSources, apiBase, fetchImpl }) {
  const data = normalizeRailRoute(result || {});
  const card = el("section", "schedule-card rail-route-card");
  const head = el("div", "schedule-head");
  const hasOd = !!(data.from_station || data.to_station);
  const title = hasOd ? `${data.from_station || "—"} → ${data.to_station || "—"}` : data.line_name || "铁路径路";
  const titleWrap = el("div", "schedule-code-wrap");
  titleWrap.appendChild(el("strong", "schedule-code", title));
  head.appendChild(titleWrap);
  if (data.total_distance_km != null) {
    head.appendChild(el("span", "rail-route-km-badge", `${data.approximate ? "约 " : ""}${data.total_distance_km} km`));
  }
  const meta = el("div", "rail-route-meta");
  meta.appendChild(el("span", "rail-route-mode", data.mode_label));
  if (data.line_name && hasOd) meta.appendChild(el("span", "reform-pill", data.line_name));
  if (data.mileage_label) meta.appendChild(el("span", "route-basis", data.mileage_label));
  card.append(head, meta);
  if (data.via.length) card.appendChild(el("div", "route-via", "经由 " + data.via.join(" → ")));
  if (!data.error) {
    const sketch = diagram(data, el);
    if (sketch) card.appendChild(sketch);
  }
  if (!data.error && data.stations.length && ["success", "partial"].includes(data.status)) {
    card.appendChild(renderRouteSpots(data, {el, apiBase, fetchImpl}));
  }
  const segmented = !!data.segments.length;
  const rows = segmented ? data.segments : data.stations;
  const limit = segmented ? 8 : 10;
  if (rows.length) {
    const timeline = el("ol", "route-timeline");
    const toggle = el("button", "station-screen-toggle");
    toggle.type = "button";
    let expanded = false;
    function renderRows() {
      timeline.replaceChildren();
      const shown = expanded ? rows : rows.slice(0, limit);
      shown.forEach((row, i) => {
        const item = el("li", "route-timeline-item");
        const axis = el("span", "route-node-axis");
        axis.setAttribute("aria-hidden", "true");
        const line = el("span", "route-node-line" + (i === 0 ? " first" : "") + (i === rows.length - 1 ? " last" : ""));
        axis.append(line, el("span", "route-node-dot"));
        const body = el("div", "route-node-body");
        const top = el("div", "route-node-head");
        top.appendChild(el("strong", "route-seg-line", segmented ? row.line_name : row));
        if (segmented && row.distance_km != null) top.appendChild(el("span", "route-seg-km", `${row.distance_km} km`));
        body.appendChild(top);
        if (segmented) {
          const parts = [];
          if (row.from_station || row.to_station) parts.push(`${row.from_station || "—"} → ${row.to_station || "—"}`);
          if (row.stations.length > 2) parts.push(`${row.stations.length} 站`);
          if (parts.length) body.appendChild(el("div", "route-node-sub", parts.join(" · ")));
        }
        item.append(axis, body);
        timeline.appendChild(item);
      });
      toggle.textContent = expanded ? "收起径路" : `展开全部 ${rows.length} ${segmented ? "段" : "站"}`;
      toggle.setAttribute("aria-expanded", String(expanded));
    }
    renderRows();
    card.appendChild(timeline);
    if (rows.length > limit) {
      toggle.addEventListener("click", () => { expanded = !expanded; renderRows(); });
      card.appendChild(toggle);
    }
  } else if (!data.error && !data.note) {
    card.appendChild(el("div", "schedule-note", "暂无径路明细。"));
  }
  if (data.error) card.appendChild(el("div", "error-box", data.error));
  if (data.note) card.appendChild(el("div", "schedule-note", data.note));
  appendCardSources(card, data.sources.map(source => SOURCE_NAMES.get(source) ?? source));
  return card;
}
