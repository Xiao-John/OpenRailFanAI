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
