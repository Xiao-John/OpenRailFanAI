import assert from "node:assert/strict";
import { normalizeRailRoute } from "../src/display-result.js";

const result = normalizeRailRoute({
  schema_version: 2, kind: "rail_route", status: "success", mode: "shortest",
  from_station: "北京南", to_station: "上海虹桥", total_km: 1303.2,
  nodes: [
    { station: "北京南", segment_km: 0 },
    { station: "济南西", line: "京沪高铁", segment_km: 406.2 },
    { station: "上海虹桥", line: "京沪高铁", segment_km: 897 },
  ],
});
assert.equal(result.total_distance_km, 1303.2);
assert.equal(result.mode_label, "铁路最短径路");
assert.deepEqual(result.stations, ["北京南", "济南西", "上海虹桥"]);
assert.equal(result.segments.length, 2);
assert.deepEqual(result.segments[0], {
  line_name: "京沪高铁", from_station: "北京南", to_station: "济南西",
  distance_km: 406.2, stations: ["北京南", "济南西"],
});
const legacy = normalizeRailRoute({ stations: ["北京", "上海"], total_distance_km: 1463,
  segments: [{ line_name: "京沪线", distance_km: 1463 }] });
assert.equal(legacy.total_distance_km, 1463);
assert.equal(legacy.segments[0].line_name, "京沪线");
assert.equal(normalizeRailRoute({ status: "failed", errors: ["轨网中未找到车站"] }).error, "轨网中未找到车站");
console.log("rail route V2 and legacy cards passed");

import { projectRailRoute, renderRailRouteCard } from "../src/rail-route.js";

const route = {
  kind: "rail_route", status: "success", mode: "shortest", from_station: "北京南", to_station: "上海虹桥",
  via_stations: ["济南西"], sources: ["local://dict.db/rail_graph", "constructor"],
  mileage_basis: "osm_track_geometry", total_km: 1297, total_km_confident: true,
  geometry: [[39.9, 116.4], [37.4, 116.3], [36.7, 116.9], [31.2, 121.3]],
  nodes: [
    { station: "北京南", telecode: "VNP", geometry_index: 0, cumulative_km: 0 },
    { station: "济南西", telecode: "JGK", geometry_index: 2, is_via: true, cumulative_km: 405, line: "京沪高铁" },
    { station: "上海虹桥", geometry_index: 3, cumulative_km: 1297, line: "京沪高铁" },
  ],
};
const model = normalizeRailRoute(route);
assert.equal(model.mode_label, "经由最短径路");
assert.equal(model.mileage_label, "轨道几何里程");
assert.deepEqual(model.markers.map(m => m.index), [0, 2, 3]);
assert.equal(model.markers[1].via, true);
const coords = projectRailRoute(model.geometry);
assert.ok(coords[0][0] < coords[3][0] && coords[0][1] < coords[3][1]);
for (const [x, y] of coords) assert.ok(x >= 17.99 && x < 302.01 && y >= 17.99 && y < 130.01);
for (const geometry of [
  null, [], [[1, 1], [1, 1]], [[30, 140], [91, 120]], [[30, 118], [30, -181]],
  [[1, 2], [0, NaN]], [[1, 2, 3], [0, 1]], [[1, 2], null, [0, 1]], Array(257).fill([1, 2]),
]) {
  const data = normalizeRailRoute({ ...route, geometry });
  assert.deepEqual(data.geometry, []);
  assert.deepEqual(data.markers, []);
  assert.equal(data.segments.length, 2);
}
for (const index of [1, null, -1, 10, 0.5]) {
  const nodes = [{ ...route.nodes[0], geometry_index: index }, ...route.nodes.slice(1)];
  assert.deepEqual(normalizeRailRoute({ ...route, nodes }).markers, []);
}
for (const invalid of [NaN, Infinity, -1, true, [], [1], "", "  ", {}]) {
  assert.equal(normalizeRailRoute({ ...route, total_km: invalid }).total_distance_km, null);
}
assert.equal(normalizeRailRoute({ ...route, mileage_basis: "passenger_tariff_route" }).mileage_label, "客运运价里程");
assert.equal(normalizeRailRoute({ ...route, status: "partial" }).mileage_label, "已收录区间");
assert.equal(normalizeRailRoute({ ...route, total_km_confident: false }).approximate, true);

class Element {
  constructor(tag, className = "", text = "") {
    this.tagName = tag;
    this.className = className;
    this.textContent = text;
    this.children = [];
    this.listeners = {};
  }
  append(...nodes) { this.children.push(...nodes); }
  appendChild(node) { this.append(node); return node; }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(k, v) { this[k] = v; }
  addEventListener(k, fn) { this.listeners[k] = fn; }
  all() { return [this, ...this.children.flatMap(c => c.all())]; }
  find(name) { return this.all().find(c => c.className === name || c["aria-label"] === name); }
}
const origDocument = globalThis.document;
globalThis.document = { createElementNS: (_ns, tag) => new Element(tag) };
try {
  let labels;
  const render = value => renderRailRouteCard(value, {
    el: (...args) => new Element(...args),
    appendCardSources: (_, values) => { labels = values; },
  });
  const card = render(route);
  assert.deepEqual(labels, ["本地轨网", "constructor"]);
  assert.equal(card.find("route-now").textContent, "经由 · 济南西 JGK");
  assert.equal(card.find("route-now-km").textContent, "累计 405 km");
  assert.equal(card.find("route-now")["aria-live"], "polite");
  card.find("下一站").listeners.click();
  assert.equal(card.find("下一站").disabled, true);
  assert.equal(card.find("route-now").textContent, "终点 · 上海虹桥");
  card.find("上一站").listeners.click();
  card.find("上一站").listeners.click();
  assert.equal(card.find("上一站").disabled, true);
  assert.equal(card.find("route-now-km").textContent, "累计 0 km");
  assert.equal(render({ ...route, status: "failed" }).find("route-diagram"), undefined);
  assert.equal(render({ ...route, geometry: [] }).find("route-diagram"), undefined);
  const via = { ...route, delta_km: 3, shared_km: 400, label: "经济南西", overlay: [
    {role: "shared", points: route.geometry.slice(0, 2)}, {role: "baseline", points: route.geometry.slice(1)},
    {role: "alternative", points: route.geometry.slice(1)},
  ]};
  const compare = { ...route, mode: "compare", options: [{ ...route, label: "最短径路", total_km: 1294 }, via,
    { ...via, label: "京沪高速线", mileage_basis: "passenger_tariff_route", delta_km: 999 }] };
  const alternatives = render(compare);
  const choices = alternatives.all().filter(n => n.className === "comparison-choice");
  assert.equal(choices.length, 3);
  assert.equal(choices[1]["aria-pressed"], "true");
  assert.ok(alternatives.find("route-diagram route-comparison-map"));
  assert.ok(alternatives.all().some(el => el.textContent === "+3 km"));
  assert.ok(!alternatives.all().some(el => el.textContent === "+999 km"));
  assert.ok(alternatives.all().some(el => el.textContent === "同向共用轨道 400 km"));
  choices[2].listeners.click();
  assert.equal(choices[2]["aria-pressed"], "true");
  assert.equal(alternatives.find("route-diagram route-comparison-map"), undefined);
  assert.equal(render({...compare, options: [route, {...via, overlay: [{role: "shared", points: [[10,20],[0,999]]}]}]})
    .find("route-diagram route-comparison-map"), undefined);
  let requests = 0;
  const exploration = renderRailRouteCard(route, { el: (...args) => new Element(...args), appendCardSources: () => {},
    apiBase: "http://localhost",
    fetchImpl: async (url, options) => {
      requests++;
      assert.equal(url, "http://localhost/api/rail-route/spots");
      assert.equal(options.method, "POST");
      assert.deepEqual(JSON.parse(options.body).stations, ["北京南", "济南西", "上海虹桥"]);
      assert.deepEqual(JSON.parse(options.body).lines, ["京沪高铁"]);
      return {ok: true, json: async () => ({status: "success", total: 2, items: [
        {matched_station: "北京南", name: "万芳桥", url: "https://www.bilibili.com/read/cv12", pub_time: "2021-02-09", status: "active"},
        {matched_station: "上海虹桥", name: "线路所", url: "javascript:void(0)", status: "uncertain"},
        {matched_station: "北京南", name: "旧桥", status: "fenced_or_closed"},
        {matched_station: "上海南", name: "其他站"},
      ]})};
    }});
  const toggle = exploration.find("station-screen-toggle route-spots-toggle");
  assert.equal(requests, 0);
  await toggle.listeners.click();
  assert.equal(requests, 1);
  assert.equal(exploration.all().filter(n => n.className === "route-spot-group").length, 2);
  assert.equal(exploration.all().filter(n => n.className === "route-spot-source").length, 1);
  assert.ok(exploration.all().some(n => n.textContent.includes("2021-02-09") && n.textContent.includes("待复核")));
  assert.ok(!exploration.all().some(n => n.textContent === "旧桥" || n.textContent === "其他站"));
  await toggle.listeners.click();
  assert.equal(exploration.find("route-spots-body").hidden, true);
  await toggle.listeners.click();
  assert.equal(requests, 1);
  const long = render({ segments: Array(14).fill({ line_name: "甲乙线", distance_km: 4 }) });
  const expand = long.find("station-screen-toggle");
  assert.equal(long.find("route-timeline").children.length, 8);
  expand.listeners.click();
  assert.equal(expand["aria-expanded"], "true");
  assert.equal(long.find("route-timeline").children.length, 14);
  expand.listeners.click();
  assert.equal(long.find("route-timeline").children.length, 8);
} finally {
  if (origDocument === undefined) delete globalThis.document;
  else globalThis.document = origDocument;
}
console.log("rail route map, accessible navigation, fallbacks and timeline passed");
