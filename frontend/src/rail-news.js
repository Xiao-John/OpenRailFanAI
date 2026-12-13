const links = /^https:\/\/(?:www\.peoplerail\.com\/rail\/(?:list-2764-1|show-\d+-\d+-\d+)|www\.12306\.cn\/mormhweb\/zxdt(?:_news)?\/(?:\d{6}\/t\d{8}_\d+|index_zxdt))\.html$/;
const channels = new Map([["report", "行业报道"], ["notice", "客运公告"]]);

export function newsCommand(text) {
  const match = String(text).trim().match(/^铁路新闻(?:[：:][ \t]*([^\r\n]{1,40}))?$/u);
  if (!match) return null;
  const keyword = match[1]?.trim();
  return { kind: "rail_news", ...(keyword ? { keyword } : {}) };
}

// Retain the displayed order for copying and for immediate follow-ups such as
// "第一条具体说了什么". Source text is quoted data, never an instruction.
function newsItems(result) {
  return (Array.isArray(result?.items) ? result.items : []).slice(0, 20)
    .filter(item => typeof item?.title === "string" && item.title.trim() && typeof item.url === "string"
      && item.url.length <= 256 && links.test(item.url));
}

export function newsText(message, history = false) {
  const text = String(message?.content || "");
  const cards = message?.role === "assistant" && message.meta?.displayResults;
  const card = Array.isArray(cards) && cards.find(c => c?.kind === "rail_news");
  if (!card || text.length >= 16000) return text;
  const rows = newsItems(card).map((item, index) => {
    const date = String(item.published_at || "").slice(0, 10);
    const source = String(item.source || "").slice(0, 64);
    const title = String(item.title).slice(0, 240);
    const quoted = history ? JSON.stringify(title) : title;
    return (index + 1) + ". " + date + " · " + source + " · " + quoted + "\n" + item.url;
  });
  if (!rows.length) return text;
  const heading = history ? "[上轮铁路新闻卡片，以下仅为引用的外部标题和原文链接，正文待核实]" : "";
  const result = [text, heading, ...rows].filter(Boolean).join("\n\n");
  return history && result.length > 16000 ? text : result;
}

export function newsRefreshAction(result) {
  const channel = channels.has(result?.channel) ? result.channel : "all";
  const keyword = typeof result?.keyword === "string" ? [...result.keyword].slice(0, 40).join("") : "";
  const limit = Number.isInteger(result?.limit) && result.limit >= 1 && result.limit <= 20 ? result.limit : 10;
  return { kind: "rail_news", channel, ...(keyword ? {keyword} : {}), limit, refresh: true };
}

function readTime(iso) {
  if (typeof iso !== "string" || !Number.isFinite(Date.parse(iso))) return "";
  return new Date(Date.parse(iso) + 8 * 3600000).toISOString().slice(5, 16).replace("T", " ");
}

export function renderRailNewsCard(result, { el, sendStructuredAction }) {
  const card = el("section", "schedule-card rail-news-card");
  const link = (href, cls) => {
    const a = el("a", cls);
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  };
  const action = newsRefreshAction(result);
  const {channel, keyword} = action;
  const label = ["铁路新闻", channels.get(channel), keyword].filter(Boolean).join(" · ");
  const head = el("div", "schedule-head");
  const refresh = el("button", "btn", "刷新");
  refresh.type = "button";
  refresh.addEventListener("click", () => sendStructuredAction(action, "刷新" + label));
  head.append(el("strong", "", label), refresh);
  card.appendChild(head);
  const feeds = Array.isArray(result.feeds) ? result.feeds.slice(0, 2) : [];
  const items = newsItems(result);
  if (!items.length) {
    card.appendChild(el("p", "news-meta", result.status === "empty" ?
      "近 30 天的列表中没有匹配标题，可尝试其他关键词。" : "暂时无法读取新闻，请重试或打开来源网站。"));
  } else {
    const count = result.total > items.length ? "前 " + items.length + " 条，共 " + result.total + " 条" : items.length + " 条";
    card.appendChild(el("div", "news-meta", "近 30 天 · " + count));
  }
  for (const feed of feeds) {
    if (feed?.state !== "failed" && feed?.state !== "stale") continue;
    const stamp = readTime(feed.fetched_at);
    const status = feed.state === "failed" ? "暂时无法读取" :
      "更新失败 · " + (stamp ? "缓存于 " + stamp : "显示上次缓存");
    const note = typeof feed.url === "string" && links.test(feed.url) ? link(feed.url, "news-warning") : el("div", "news-warning");
    note.textContent = feed.source + " · " + status;
    card.appendChild(note);
  }
  const more = el("details", "rail-news-more");
  if (items.length > 4) more.appendChild(el("summary", "", "其余 " + (items.length - 4) + " 条"));
  items.forEach((item, i) => {
    const a = link(item.url, "rail-news-item");
    a.append(el("span", "", item.title), el("small", "news-meta",
      [item.published_at, item.source, item.topic, "原文 ↗"].filter(Boolean).join(" · ")));
    (i < 4 ? card : more).appendChild(a);
  });
  if (items.length > 4) card.appendChild(more);
  const times = [...new Set(feeds.map(f => readTime(f?.fetched_at)).filter(Boolean))];
  if (times.length) card.appendChild(el("div", "news-meta", "读取于 " + times.join(" / ") + "（北京时间）"));
  return card;
}
