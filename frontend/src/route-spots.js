import { safeHttpSource } from "./source-links.js";

function spotCard(item, el) {
  const card = el("article", "route-spot");
  card.appendChild(el("strong", "", item.name || "机位"));
  const status = item.status === "active" ? "原文称可拍" : "待现场核实";
  const verification = item.confidence === "L2_verified" ? "已交叉核对" : "待复核";
  const match = item.matched_line ? "关联车站及" + item.matched_line : "关联车站";
  card.appendChild(el("div", "schedule-note", [item.city, "原文 " + (item.pub_time || "日期未知"), status, verification, match].filter(Boolean).join(" · ")));
  const subjects = Array.isArray(item.subjects) ? item.subjects.slice(0, 5).join("、") : "";
  for (const [label, text] of [["位置", item.location_hint], ["可拍", subjects], ["光线", item.lighting],
    ["焦段", item.focal_length], ["到达方式", item.access_and_safety]]) {
    if (text) card.appendChild(el("p", "", label + " · " + text));
  }
  const href = safeHttpSource(item.url);
  if (href) {
    const link = el("a", "route-spot-source", (item.article_title || "查看原文") + " ↗");
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    card.appendChild(link);
  }
  return card;
}

/** Request exact station associations only after an explicit tap. Each route owns its panel. */
export function renderRouteSpots(route, { el, apiBase = "", fetchImpl = fetch }) {
  const panel = el("div", "route-spots");
  const toggle = el("button", "station-screen-toggle route-spots-toggle", "探索沿线机位");
  toggle.type = "button";
  toggle.setAttribute("aria-expanded", "false");
  const body = el("div", "route-spots-body");
  body.hidden = true;
  body.setAttribute("aria-live", "polite");
  panel.append(toggle, body);
  const stations = route.stations;
  const lines = [...new Set(route.segments.map(s => s.line_name).filter(s => s && s !== "未命名线路"))];
  let ready = false, loading = false;
  async function load(limit = 24) {
    if (loading) return;
    loading = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    body.replaceChildren(el("div", "schedule-note", "正在匹配沿途车站…"));
    try {
      const response = await fetchImpl(apiBase + "/api/rail-route/spots", {
        method: "POST", headers: {"Content-Type": "application/json"}, signal: controller.signal,
        body: JSON.stringify({stations, lines, limit}),
      });
      if (!response.ok) throw new Error("route spots");
      const data = await response.json();
      if (!["success", "empty"].includes(data.status) || !Array.isArray(data.items)) throw new Error("route spots");
      const groups = new Map();
      const items = data.items.slice(0, limit).filter(i => i && i.status !== "fenced_or_closed" &&
        stations.includes(i.matched_station));
      ready = true;
      if (!items.length) {
        body.replaceChildren(el("div", "schedule-note", "当前机位库没有与沿途车站匹配的可展示记录。"));
        return;
      }
      body.replaceChildren(el("strong", "", "沿线机位 · 已列 " + items.length + " / " + data.total + " 个"),
        el("div", "schedule-note", "按原文关联车站排序，实际位置和开放情况请以现场为准。"));
      for (const item of items) {
        if (!groups.has(item.matched_station)) groups.set(item.matched_station, []);
        groups.get(item.matched_station).push(item);
      }
      let first = true;
      for (const [name, spots] of groups) {
        const section = el("details", "route-spot-group");
        section.open = first;
        first = false;
        section.appendChild(el("summary", "", name + " · " + spots.length + " 个机位"));
        for (const item of spots) section.appendChild(spotCard(item, el));
        body.appendChild(section);
      }
      if (data.truncated && limit < 60) {
        const more = el("button", "station-screen-toggle", "查看更多机位");
        more.type = "button";
        more.addEventListener("click", () => load(60));
        body.appendChild(more);
      }
    } catch {
      ready = false;
      const retry = el("button", "station-screen-toggle", "重试");
      retry.type = "button";
      retry.addEventListener("click", () => load(limit));
      body.replaceChildren(el("div", "schedule-note", "未能读取本地机位资料，请检查离线词典。"), retry);
    } finally {
      clearTimeout(timeout);
      loading = false;
    }
  }
  toggle.addEventListener("click", () => {
    body.hidden = !body.hidden;
    toggle.setAttribute("aria-expanded", String(!body.hidden));
    toggle.textContent = body.hidden ? "探索沿线机位" : "收起沿线机位";
    if (!body.hidden && !ready) return load();
  });
  return panel;
}
