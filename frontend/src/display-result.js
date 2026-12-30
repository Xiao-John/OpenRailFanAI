// Discriminated UI result contract (v1 + v2). Missing/unknown kinds stay on legacy Markdown.
const KINDS = new Set([
  "train_schedule",
  "train_schedule_batch",
  "train_comparison",
  "ticket_fare",
  "emu_routing",
  "rail_code_alias",
  "station_screen",
  "rail_news",
  "rail_route",
  "data_export",
  "raillog_summary",
  "raillog_draft",
  "spotting_window",
  "photo_spots",
  "transfer_plan",
  "memory_candidates",
  "memory_results",
  "empty",
  "error",
]);
export const DISPLAY_SCHEMA_VERSION = 1;
export const DISPLAY_SCHEMA_VERSION_V2 = 2;
export const SUPPORTED_DISPLAY_SCHEMA_VERSIONS = new Set([1, 2]);

export function normalizeDisplayResults(value) {
  if (!Array.isArray(value)) return [];
  return value.filter((item) => item && typeof item === "object"
    && KINDS.has(item.kind) && typeof item.status === "string"
    && (item.schema_version == null || SUPPORTED_DISPLAY_SCHEMA_VERSIONS.has(item.schema_version)));
}

export function extractTrainMeta(result) {
  if (!result || typeof result !== "object") return null;
  const raw = result.train_meta && typeof result.train_meta === "object" ? result.train_meta : null;
  const reformAlias = (raw && raw.reform_alias && typeof raw.reform_alias === "object")
    ? raw.reform_alias
    : (result.requested_train_code
      ? { old: String(result.requested_train_code), new: String(result.train_code || "") }
      : null);
  if (!raw && !reformAlias) return null;
  return {
    code: (raw && raw.code) || result.train_code || null,
    prefix: (raw && raw.prefix) || null,
    tier: (raw && raw.tier) || null,
    tier_label: (raw && raw.tier_label) || null,
    max_speed_kmh: raw && raw.max_speed_kmh != null ? raw.max_speed_kmh : null,
    is_emu: !!(raw && raw.is_emu),
    reform_alias: reformAlias,
  };
}

export function tierBadgeTone(tier) {
  const t = String(tier || "").toLowerCase();
  if (t === "high_speed_x") return "x";
  if (t === "high_speed_g") return "g";
  if (t === "high_speed_t" || t === "high_speed_k") return "tk";
  if (t === "emu_d" || t === "intercity_c" || t === "suburban_s") return "emu";
  if (t === "tourist_y") return "y";
  if (t.startsWith("conventional_") || t === "service_or_freight") return "conv";
  return "conv";
}

export function mergeDisplayCard(list, card) {
  const existing = Array.isArray(list) ? [...list] : [];
  if (!card || typeof card !== "object") return existing;
  if (card.card_id) {
    const idx = existing.findIndex((item) => item && item.card_id === card.card_id);
    if (idx >= 0) {
      existing[idx] = card;
      return existing;
    }
  }
  existing.push(card);
  return existing;
}

function inferTierFromCode(code) {
  const prefix = String(code || "").trim().toUpperCase().match(/^[A-Z]/)?.[0] || "";
  if (prefix === "X") return { prefix: "X", tier: "high_speed_x", tier_label: "X" };
  if (prefix === "G") return { prefix: "G", tier: "high_speed_g", tier_label: "G" };
  if (prefix === "T") return { prefix: "T", tier: "high_speed_t", tier_label: "T" };
  if (prefix === "K") return { prefix: "K", tier: "high_speed_k", tier_label: "K" };
  if (prefix === "D") return { prefix: "D", tier: "emu_d", tier_label: "D" };
  if (prefix === "C") return { prefix: "C", tier: "intercity_c", tier_label: "C" };
  if (prefix === "S") return { prefix: "S", tier: "suburban_s", tier_label: "S" };
  if (prefix === "Y") return { prefix: "Y", tier: "tourist_y", tier_label: "Y" };
  if (prefix === "Z") return { prefix: "Z", tier: "conventional_z", tier_label: "Z" };
  return prefix ? { prefix, tier: "conventional_other", tier_label: prefix } : null;
}

export function normalizeStationScreen(result) {
  if (!result || typeof result !== "object") return null;
  const rawRows = Array.isArray(result.rows)
    ? result.rows
    : (Array.isArray(result.trains) ? result.trains : []);
  const rows = [];
  for (const row of rawRows) {
    if (!row || typeof row !== "object") continue;
    const trainCode = row.train_code || row.code || "";
    if (!trainCode) continue;
    const meta = extractTrainMeta(row) || inferTierFromCode(trainCode);
    rows.push({
      train_code: String(trainCode),
      from_station: row.from_station || row.origin || "",
      to_station: row.to_station || row.destination || row.terminal || "",
      arrive_time: row.arrive_time || row.arrival_time || "",
      depart_time: row.depart_time || row.start_time || row.departure_time || "",
      platform: row.platform || row.ticket_gate || "",
      waiting_room: row.waiting_room || row.wicket || "",
      train_model: row.train_model || row.emu_type || row.model || "",
      bureau: row.bureau || row.depot || "",
      direction: row.direction || row.stop_type || "",
      status_text: row.status_text || row.state || "",
      train_meta: meta,
    });
  }
  const total = result.total != null
    ? Number(result.total)
    : (result.count != null ? Number(result.count) : rows.length);
  return {
    status: result.status || (rows.length ? "success" : "empty"),
    station: result.station || result.station_name || "",
    date: result.date || result.train_date || "",
    fetched_at: result.fetched_at || "",
    total: Number.isFinite(total) ? total : rows.length,
    rows,
    sources: Array.isArray(result.sources) ? result.sources : [],
    note: result.note || "",
    error: result.error || "",
  };
}

export function normalizeRailRoute(result) {
  if (!result || typeof result !== "object") return null;
  const nodes = Array.isArray(result.nodes) ? result.nodes.filter(node => node && typeof node.station === "string" && node.station.trim()) : [];
  const distance = value => {
    if (typeof value !== "number" && !(typeof value === "string" && value.trim())) return null;
    const km = toFiniteNumber(value);
    return km != null && km >= 0 ? km : null;
  };
  const points = result.geometry;
  // Preserve original indices or omit the sketch entirely. Filtering bad
  // points would silently associate a stop with a different vertex.
  const geometry = Array.isArray(points) && points.length >= 2 && points.length <= 256 &&
    points.every(p => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite) &&
      Math.abs(p[0]) <= 90 && Math.abs(p[1]) <= 180) &&
    points.some(p => p[0] !== points[0][0] || p[1] !== points[0][1]) ? points : [];
  const mapped = nodes.filter(n => Number.isInteger(n.geometry_index) &&
    n.geometry_index >= 0 && n.geometry_index < geometry.length).map(n => ({
    station: n.station,
    index: n.geometry_index,
    telecode: typeof n.telecode === "string" ? n.telecode : "",
    via: n.is_via === true,
    cumulative: n.cumulative_confirmed === false ? null : distance(n.cumulative_km),
  }));
  // Long routes can omit intermediate indices, never the two termini.
  const markers = nodes[0]?.geometry_index === 0 && nodes[nodes.length - 1]?.geometry_index === geometry.length - 1 &&
    mapped.every((m, i) => !i || m.index > mapped[i - 1].index) ? mapped : [];
  const via = Array.isArray(result.via_stations)
    ? result.via_stations.filter(v => typeof v === "string" && v.trim()).slice(0, 3)
    : nodes.filter(n => n.is_via === true).slice(0, 3).map(n => n.station);
  const rawSegments = Array.isArray(result.segments) && result.segments.length ? result.segments : nodes.slice(1).map((node, index) => ({
    line_name: node.line || result.line_name || "未命名线路",
    from_station: nodes[index].station,
    to_station: node.station,
    distance_km: node.segment_km,
    stations: [nodes[index].station, node.station],
  }));
  const segments = [];
  for (const seg of rawSegments) {
    if (!seg || typeof seg !== "object") continue;
    const lineName = seg.line_name || seg.name || "";
    if (!lineName) continue;
    segments.push({
      line_name: String(lineName),
      from_station: seg.from_station || seg.start || "",
      to_station: seg.to_station || seg.end || "",
      distance_km: distance(seg.distance_km),
      stations: Array.isArray(seg.stations) ? seg.stations.filter(Boolean).map(String) : [],
    });
  }
  const stations = Array.isArray(result.stations) && result.stations.length ? result.stations.filter(Boolean).map(String) : nodes.map(node => node.station);
  const mode = result.mode || "shortest";
  const isDesignated = mode === "designated" || mode === "designated_line";
  const rawTotal = result.total_km ?? result.total_distance_km ?? result.distance_km;
  return {
    status: result.status || (segments.length || stations.length ? "success" : "empty"),
    from_station: result.from_station || result.origin || "",
    to_station: result.to_station || result.destination || "",
    mode,
    mode_label: result.mode_label || (isDesignated ? "指定线路径路" : via.length ? "经由最短径路" : "铁路最短径路"),
    line_name: result.line_name || "",
    total_distance_km: distance(rawTotal),
    approximate: result.total_km_confident === false,
    mileage_label: result.is_partial || result.status === "partial" ? "已收录区间"
      : result.mileage_basis === "osm_track_geometry" ? "轨道几何里程"
      : result.mileage_basis === "passenger_tariff_route" ? "客运运价里程" : "",
    via, markers, geometry,
    segments,
    stations,
    sources: Array.isArray(result.sources) ? result.sources : [],
    note: result.note || (result.status === "empty" ? result.message : "") || "",
    error: result.error || (Array.isArray(result.errors) ? result.errors.filter(Boolean).join("；") : "") ||
      (["error", "failed"].includes(result.status) ? result.message || "径路查询失败" : ""),
  };
}

function toFiniteNumber(value) {
  if (value == null || value === "" || typeof value === "boolean") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function extractClockFromIso(value) {
  const m = String(value || "").match(/T(\d{2}:\d{2})/);
  return m ? m[1] : "";
}

function normalizeNotes(result) {
  if (Array.isArray(result.notes)) return result.notes.filter(Boolean).map(String);
  if (result.note) return [String(result.note)];
  return [];
}

export function normalizeRailLogSummary(result) {
  if (!result || typeof result !== "object") return null;
  const d = result.data && typeof result.data === "object" ? result.data : result;
  const rawItems = Array.isArray(d.items)
    ? d.items
    : (Array.isArray(d.recent_trips)
      ? d.recent_trips
      : (Array.isArray(d.entries)
        ? d.entries
        : (Array.isArray(result.items) ? result.items : [])));
  const items = [];
  for (const item of rawItems) {
    if (!item || typeof item !== "object") continue;
    const trainCode = item.train_code || item.code || "";
    const meta = trainCode ? (extractTrainMeta(item) || inferTierFromCode(trainCode)) : null;
    items.push({
      id: item.id != null ? String(item.id) : "",
      date: item.date ? String(item.date) : "",
      train_code: String(trainCode),
      from_station: item.from_station || item.origin || "",
      to_station: item.to_station || item.destination || "",
      emu_no: item.emu_no || "",
      emu_model: item.emu_model || item.model || "",
      mileage_km: toFiniteNumber(item.mileage_km),
      line: item.line || "",
      notes: item.notes || "",
      kind: item.kind || "",
      target: item.target || "",
      label: item.label || "",
      train_meta: meta,
    });
  }
  const rawTripCount = d.trip_count ?? d.total_trips ?? d.total ?? result.trip_count ?? result.total;
  const tripCountNum = toFiniteNumber(rawTripCount);
  const trip_count = tripCountNum != null ? tripCountNum : items.length;

  let mileage_km = toFiniteNumber(d.mileage_km ?? d.total_mileage_km ?? result.mileage_km ?? result.total_mileage_km);
  if (mileage_km == null && items.some((it) => it.mileage_km != null)) {
    mileage_km = Number(items.reduce((acc, it) => acc + (it.mileage_km || 0), 0).toFixed(1));
  }

  let station_count = toFiniteNumber(d.station_count ?? result.station_count);
  if (station_count == null) {
    const stations = new Set();
    for (const it of items) {
      if (it.from_station) stations.add(it.from_station);
      if (it.to_station) stations.add(it.to_station);
    }
    station_count = stations.size;
  }

  let emu_count = toFiniteNumber(d.emu_count ?? result.emu_count);
  if (emu_count == null) {
    const emus = new Set();
    for (const it of items) {
      if (it.emu_no) emus.add(it.emu_no);
    }
    emu_count = emus.size;
  }

  const groups = Array.isArray(d.groups)
    ? d.groups.filter((g) => g && typeof g === "object").map((g) => ({
      key: String(g.key || "未分类"),
      trip_count: toFiniteNumber(g.trip_count) ?? 0,
      mileage_km: toFiniteNumber(g.mileage_km),
    }))
    : [];

  return {
    status: result.status || (items.length || trip_count > 0 || groups.length ? "success" : "empty"),
    collection: String(d.collection || result.collection || "entries"),
    trip_count,
    mileage_km,
    mileage_missing_count: toFiniteNumber(d.mileage_missing_count ?? result.mileage_missing_count) ?? 0,
    station_count,
    emu_count,
    observed_emu_models: Array.isArray(d.observed_emu_models)
      ? d.observed_emu_models.filter(Boolean).map(String)
      : [],
    group_by: d.group_by || "",
    groups,
    items,
    sources: Array.isArray(result.sources) ? result.sources : [],
    note: normalizeNotes(result).join(" "),
    error: result.error || "",
  };
}

export function normalizeRailLogDraft(result) {
  if (!result || typeof result !== "object") return null;
  const d = result.data && typeof result.data === "object" ? result.data : result;
  const rawFields = (d.fields && typeof d.fields === "object")
    ? d.fields
    : ((d.entry && typeof d.entry === "object") ? d.entry : {});
  const fieldKeys = [
    "date", "train_code", "from_station", "to_station",
    "emu_no", "emu_model", "mileage_km", "line", "notes",
    "kind", "target", "label",
  ];
  const fields = {};
  for (const key of fieldKeys) {
    const val = rawFields[key] !== undefined ? rawFields[key] : d[key];
    if (val != null && val !== "") fields[key] = val;
  }
  const trainCode = fields.train_code ? String(fields.train_code) : "";
  return {
    status: result.status || d.status || "pending_confirmation",
    draft_id: String(d.draft_id || result.draft_id || ""),
    operation: String(d.operation || result.operation || "create"),
    entry_id: String(d.entry_id || result.entry_id || ""),
    fields,
    train_meta: trainCode ? (extractTrainMeta(fields) || inferTierFromCode(trainCode)) : null,
    editable_fields: Array.isArray(d.editable_fields) ? d.editable_fields.map(String) : [],
    sources: Array.isArray(result.sources) ? result.sources : [],
    note: normalizeNotes(result).join(" "),
    error: result.error || "",
  };
}

export function normalizeSpottingWindow(result) {
  if (!result || typeof result !== "object") return null;
  const query = result.query && typeof result.query === "object" ? result.query : {};
  const station = String(result.station || query.station || query.station_or_spot || "");
  const spot_name = String(result.spot_name || query.station_or_spot || station);
  const date = String(result.date || query.date || "");
  const start_time = String(result.start_time || query.start_time || extractClockFromIso(result.start_datetime) || "");
  const end_time = String(result.end_time || query.end_time || extractClockFromIso(result.end_datetime) || "");
  const rawItems = Array.isArray(result.items)
    ? result.items
    : (Array.isArray(result.trains) ? result.trains : []);
  const items = [];
  for (const item of rawItems) {
    if (!item || typeof item !== "object") continue;
    const trainCode = item.train_code || item.code || "";
    if (!trainCode) continue;
    const emuRecs = Array.isArray(item.emu_records) ? item.emu_records : [];
    const firstEmu = emuRecs.find((r) => r && (r.emu_no_display || r.emu_no));
    items.push({
      train_code: String(trainCode),
      train_meta: extractTrainMeta(item) || inferTierFromCode(trainCode),
      date: String(item.date || date),
      station: String(item.station || station),
      station_time: String(item.station_time || item.pass_time || item.depart_time || item.arrive_time || ""),
      station_time_kind: String(item.station_time_kind || item.action || ""),
      direction: String(item.direction || ""),
      rolling_stock: String(item.rolling_stock || ""),
      rolling_stock_own: String(item.rolling_stock_own || ""),
      emu_no: String((firstEmu && (firstEmu.emu_no_display || firstEmu.emu_no)) || item.emu_no || ""),
    });
  }
  const coverage = result.coverage && typeof result.coverage === "object" ? result.coverage : {};
  return {
    status: result.status || (items.length ? "success" : "empty"),
    station,
    spot_name,
    date,
    start_time,
    end_time,
    items,
    spot_docs: Array.isArray(result.spot_docs) ? result.spot_docs : [],
    coverage,
    notes: normalizeNotes(result),
    sources: Array.isArray(result.sources) ? result.sources : [],
    error: result.error || "",
  };
}

export function normalizeTransferPlan(result) {
  if (!result || typeof result !== "object") return null;
  const query = result.query && typeof result.query === "object" ? result.query : {};
  const coverage = result.coverage && typeof result.coverage === "object" ? result.coverage : {};
  const origin = String(result.origin || result.from_station || query.origin || "");
  const destination = String(result.destination || result.to_station || query.destination || "");
  const date = String(result.date || query.date || "");
  const via_station = String(result.via_station || coverage.via_station || query.via_station || "");

  const rawPlans = Array.isArray(result.items)
    ? result.items
    : (Array.isArray(result.plans)
      ? result.plans
      : (Array.isArray(result.legs)
        ? [{
          legs: result.legs,
          transfer: result.transfer || null,
          total_duration_min: result.total_duration_min,
          reference_total_price: result.reference_total_price,
        }]
        : []));

  const items = [];
  for (const plan of rawPlans) {
    if (!plan || typeof plan !== "object") continue;
    const rawLegs = Array.isArray(plan.legs) ? plan.legs : [];
    const legs = [];
    for (const leg of rawLegs) {
      if (!leg || typeof leg !== "object") continue;
      const code = leg.train_code || leg.code || "";
      if (!code) continue;
      legs.push({
        train_code: String(code),
        train_meta: extractTrainMeta(leg) || inferTierFromCode(code),
        from_station: String(leg.from_station || leg.origin || ""),
        to_station: String(leg.to_station || leg.destination || ""),
        date: String(leg.date || date),
        start_time: String(leg.start_time || leg.depart_time || ""),
        arrive_time: String(leg.arrive_time || ""),
        duration_min: toFiniteNumber(leg.duration_min),
        arrival_day_offset: toFiniteNumber(leg.arrival_day_offset) ?? 0,
        reference_price: leg.reference_price != null && leg.reference_price !== "" ? String(leg.reference_price) : null,
        price_seat: String(leg.price_seat || ""),
      });
    }
    if (!legs.length) continue;
    let transfer = null;
    if (plan.transfer && typeof plan.transfer === "object") {
      const t = plan.transfer;
      const intervalMin = toFiniteNumber(t.interval_min ?? t.wait_min ?? t.gap_min);
      const cross = !!t.cross_station;
      const warnings = Array.isArray(t.warnings) ? t.warnings.filter(Boolean).map(String) : [];
      const risk = Boolean(t.risk || warnings.length || cross || (intervalMin != null && intervalMin < 20));
      transfer = {
        arrival_station: String(t.arrival_station || t.station || legs[0].to_station || ""),
        departure_station: String(t.departure_station || t.station || (legs[1] && legs[1].from_station) || ""),
        interval_min: intervalMin,
        cross_station: cross,
        risk,
        warnings,
      };
    }
    items.push({
      legs,
      transfer,
      total_duration_min: toFiniteNumber(plan.total_duration_min),
      total_mileage_km: toFiniteNumber(plan.total_mileage_km),
      reference_total_price: plan.reference_total_price != null && plan.reference_total_price !== ""
        ? String(plan.reference_total_price)
        : null,
    });
  }

  return {
    status: result.status || (items.length ? "success" : "empty"),
    origin: origin || (items[0] && items[0].legs[0] && items[0].legs[0].from_station) || "",
    destination: destination || (items[0] && items[0].legs[items[0].legs.length - 1] && items[0].legs[items[0].legs.length - 1].to_station) || "",
    date,
    via_station,
    items,
    coverage,
    notes: normalizeNotes(result),
    sources: Array.isArray(result.sources) ? result.sources : [],
    error: result.error || "",
  };
}
