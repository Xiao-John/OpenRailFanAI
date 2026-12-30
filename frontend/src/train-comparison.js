// The model chooses the order of registered blocks. The timetable stays local.
const metrics = { earliest: "最早到达", latest: "最晚出发", fastest: "用时最短", fewest: "停站最少" };
const sorts = { departure: "出发", arrival: "到达", duration: "用时", stops: "停站" };
const number = n => String(n).padStart(2, "0");
export function comparisonTime(minute) {
  const days = Math.floor(minute / 1440);
  return number(Math.floor(minute / 60) % 24) + ":" + number(minute % 60) + (days ? " +" + days : "");
}
const duration = m => (m >= 60 ? Math.floor(m / 60) + "时" : "") + (m % 60 ? m % 60 + "分" : "");
const clock = comparisonTime;

export function comparisonRows(trains, after, before, sort) {
  const key = Object.hasOwn(sorts, sort) ? sort : "departure";
  return trains.filter(t => t.departure >= after && t.arrival <= before)
    .sort((a, b) => a[key] - b[key] || a.departure - b.departure || a.train_code.localeCompare(b.train_code));
}

export function renderComparison(data, { el, sendStructuredAction, followup }) {
  const trains = data.trains || [];
  const card = el("section", "schedule-card train-comparison");
  if (!trains.length || !Array.isArray(data.layout)) {
    card.textContent = "没有可比较的区间时刻";
    return card;
  }
  const start = Math.min(...trains.map(t => t.departure));
  const end = Math.max(...trains.map(t => t.arrival));
  let sort = data.sort;
  let after = data.after ?? start, before = data.before ?? end;
  let choice = null;
  const updates = [];
  const heading = data.from_station + " → " + data.to_station;
  const head = el("div", "tc-head");
  const count = el("span", "tc-count");
  head.append(el("strong", "", heading), count);
  const message = el("div", "tc-note");
  function button(className, label, callback, active) {
    const b = el("button", className, label);
    b.type = "button";
    if (active !== undefined) b.setAttribute("aria-pressed", String(active));
    b.addEventListener("click", callback);
    return b;
  }
  const clear = button("tc-clear", "全部", () => { after = start; before = end; update(); });
  if (data.layout.some(row => row.includes("after") || row.includes("before"))) head.appendChild(clear);
  card.append(head, el("div", "tc-note", data.date + " 始发 · 图定时刻"));
  const hidden = el("div", "tc-note");
  function update() {
    const rows = comparisonRows(trains, after, before, sort);
    const current = rows.find(t => t.train_code === choice) || rows[0];
    count.textContent = rows.length + "/" + trains.length + " 趟";
    message.hidden = !!current;
    message.textContent = current ? "" : "当前时间范围内没有符合条件的列车。";
    clear.disabled = after === start && before === end;
    hidden.textContent = trains.filter(t => !rows.includes(t)).map(t =>
      t.train_code + (t.departure < after ? " 出发太早" : " 到达太晚")).join(" · ");
    updates.forEach(fn => fn(rows, current));
  }
  function pick(t) { choice = t.train_code; update(); }
  function component(key, parent) {
    const part = el("div", "tc-part tc-" + key);
    parent.appendChild(part);
    if (key === "after" || key === "before") {
      const lower = key === "after";
      const label = lower ? "最早出发" : "最晚到达";
      const title = el("label", "tc-filter", label);
      const value = el("strong");
      const slider = el("input");
      slider.type = "range";
      slider.min = lower ? Math.min(start, after) : Math.min(before, ...trains.map(t => t.arrival - 1));
      slider.max = lower ? Math.max(after, ...trains.map(t => t.departure + 1)) : Math.max(end, before);
      slider.step = 1;
      slider.setAttribute("aria-label", label);
      slider.addEventListener("input", () => {
        if (lower) after = Number(slider.value); else before = Number(slider.value);
        update();
      });
      title.append(value, slider);
      part.appendChild(title);
      updates.push(() => {
        slider.value = lower ? after : before;
        value.textContent = clock(Number(slider.value));
        slider.setAttribute("aria-valuetext", value.textContent);
      });
      return;
    }
    if (key === "sort") {
      for (const [id, label] of Object.entries(sorts)) {
        const b = button("tc-order", label, () => { sort = id; choice = null; update(); });
        part.appendChild(b);
        updates.push(() => b.setAttribute("aria-pressed", String(sort === id)));
      }
      return;
    }
    updates.push((rows, current) => {
      part.replaceChildren();
      part.hidden = !current;
      if (!current) return;
      if (Object.hasOwn(metrics, key)) {
        const score = { earliest: t => t.arrival, latest: t => -t.departure,
          fastest: t => t.duration, fewest: t => t.stops }[key];
        const t = rows.reduce((a, b) => score(b) < score(a) ? b : a);
        const value = key === "fastest" ? duration(t.duration) : key === "fewest" ? t.stops + " 站"
          : clock(key === "earliest" ? t.arrival : t.departure);
        const b = button("tc-stat", metrics[key], () => pick(t));
        b.append(el("strong", "", value), el("span", "", t.train_code));
        part.appendChild(b);
      } else if (key === "actions") {
        const t = current;
        const ticket = () => sendStructuredAction({kind:"ticket_query", train:t.train_code, date:t.boarding_date,
          from_station:data.from_station, to_station:data.to_station, operation:"both"},
          `查 ${t.boarding_date} ${t.train_code} ${heading} 的票价和余票`);
        const ask = () => {
          const keys = data.layout.flat();
          const conditions = [keys.includes("after") && "最早 " + clock(after) + " 出发",
            keys.includes("before") && "最晚 " + clock(before) + " 到达",
            "按" + sorts[sort] + "排序"].filter(Boolean).join("，");
          followup(`我选了 ${t.boarding_date} 的 ${t.train_code}，${heading}。${conditions}。请结合图定时刻分析这趟车是否合适。`);
        };
        part.append(el("strong", "", "已选 " + t.train_code + " · " + clock(t.departure) + " 出发"),
          button("tc-tickets", "查票价余票", ticket), button("tc-ask", "继续问", ask));
      } else if (["timeline", "table", "stops"].includes(key)) {
        if (key === "timeline") {
          const axis = el("div", "tc-line");
          axis.append(el("span", "", clock(start)), el("span", "", "区间时间轴"), el("span", "", clock(end)));
          part.appendChild(axis);
        } else if (key === "table") {
          const titles = el("div", "tc-grid");
          titles.append(...["车次", "出发", "到达", "用时", "经停"].map(name => el("span", "", name)));
          part.appendChild(titles);
        } else part.appendChild(el("div", "tc-note", "沿途停站 · 到达时刻"));
        for (const t of rows) {
          const row = button("tc-row", "", () => pick(t), t === current);
          if (key === "timeline") {
            const line = el("span", "tc-line");
            line.append(el("b", "", t.train_code), el("span", "", clock(t.departure) + " → " + clock(t.arrival)),
              el("span", "", duration(t.duration)));
            const track = el("span", "tc-track"), bar = el("span");
            bar.style.left = 100 * (t.departure - start) / (end - start) + "%";
            bar.style.width = 100 * (t.arrival - t.departure) / (end - start) + "%";
            track.appendChild(bar);
            row.append(line, track);
          } else if (key === "table") {
            row.classList.add("tc-grid");
            row.append(el("b", "", t.train_code), ...[clock(t.departure), clock(t.arrival), duration(t.duration),
              t.stops + "站"].map(v => el("span", "", v)));
          } else {
            row.append(el("b", "", t.train_code + " · 经停 " + t.stops + " 站"),
              el("span", "", t.via.map(stop => {
                const m = stop.arrival ?? stop.departure;
                return stop.station + (m == null ? "" : " " + clock(m));
              }).join(" → ") || "区间直达"));
          }
          part.appendChild(row);
        }
      }
    });
  }
  for (const group of data.layout) {
    const line = el("div", "tc-group");
    for (const key of group) component(key, line);
    card.appendChild(line);
  }
  card.append(message, hidden);
  for (const item of data.omitted || []) card.appendChild(el("div", "tc-note", "未纳入 " + item.train_code + " · " + item.reason));
  card.appendChild(el("div", "tc-note", [...new Set(trains.map(t => t.basis))].join(" · ")));
  update();
  return card;
}
