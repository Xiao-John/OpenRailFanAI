import assert from "node:assert/strict";
import { newsCommand, newsRefreshAction, newsText, renderRailNewsCard } from "../src/rail-news.js";
import { normalizeDisplayResults } from "../src/display-result.js";

assert.deepEqual(newsCommand(" 铁路新闻 "), { kind: "rail_news" });
for (const text of ["铁路新闻: 成都", "铁路新闻：成都"]) {
  assert.deepEqual(newsCommand(text), { kind: "rail_news", keyword: "成都" });
}
for (const text of ["解释铁路新闻", "铁路新闻？", "铁路新闻：\n成都", "铁路新闻:" + "x".repeat(41)]) {
  assert.equal(newsCommand(text), null);
}
class Element {
  constructor(tag, cls = "", text = "") { this.tag = tag; this.className = cls; this.textContent = text; this.children = []; }
  append(...children) { this.children.push(...children); }
  appendChild(child) { this.append(child); return child; }
  addEventListener(key, fn) { this[key] = fn; }
  all() { return [this, ...this.children.flatMap(c => c.all())]; }
}
let action;
const helpers = { el: (...args) => new Element(...args), sendStructuredAction: data => { action = data; } };
const result = {
  schema_version: 2, kind: "rail_news", status: "partial", keyword: "成都", channel: "notice", limit: 6,
  feeds: [{source: "铁路12306", state: "stale", url: "https://www.12306.cn/mormhweb/zxdt/index_zxdt.html",
           fetched_at: "2026-12-11T22:03:00+00:00"}],
  items: Array.from({length: 6}, (_, i) => ({title: "<b>原始标题</b>", published_at: "2026-12-12",
          source: "铁路12306", topic: "公告", url: "https://www.12306.cn/mormhweb/zxdt_news/202612/t20261212_" + i + ".html"})),
};
assert.deepEqual(normalizeDisplayResults([result]), [result]);
result.items.push({...result.items[0],url: "https://example.org/rail/show-1-2-3.html"}, null);
const card = renderRailNewsCard(result, helpers);
const rows = card.all().filter(el => el.className === "rail-news-item");
assert.equal(rows.length, 6);
assert.ok(rows.every(a => a.target === "_blank" && a.rel.includes("noopener") && a.href.startsWith("https://www.12306.cn/")));
assert.ok(card.all().some(el => el.textContent.includes("更新失败 · 缓存于 12-12 06:03")));
assert.ok(card.all().some(el => el.textContent.includes("2026-12-12 · 铁路12306 · 公告")));
assert.equal(rows[0].children[0].textContent, "<b>原始标题</b>");
assert.equal(card.all().find(el => el.tag === "details").children.length, 3);
card.all().find(el => el.tag === "button").click();
assert.deepEqual(action, {kind: "rail_news", channel: "notice", keyword: "成都", limit: 6, refresh: true});
assert.deepEqual(newsRefreshAction({limit: 30, keyword: null, channel: "invalid", url: "unused"}),
  {kind: "rail_news", channel: "all", limit: 10, refresh: true});
const reply = {role: "assistant", content: "读取到 6 条", meta: {displayResults: [result]}};
const text = newsText(reply, true);
assert(text.includes("6. 2026-12-12 · 铁路12306") && text.includes(result.items[5].url));
assert(!text.includes("https://example.org") && text.includes("正文待核实"));
assert(!newsText(reply).includes("正文待核实"));
assert.equal(newsText({...reply, role: "user"}, true), reply.content);
assert.equal(newsText({...reply, content: "字".repeat(15999)}, true).length, 15999);
for (const [status, text] of [["empty", "没有匹配"], ["failed", "暂时无法读取"]]) {
  assert.ok(renderRailNewsCard({status}, helpers).all().some(el => el.textContent.includes(text)));
}
console.log("Rail news command, rendering, attribution, refresh and failure states passed");
