import assert from "node:assert/strict";
import { normalizeDisplayResults } from "../src/display-result.js";
import { downloadDataExport, renderDataExportCard } from "../src/data-export.js";

class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.style = {}; this.listeners = {}; }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { this.children.push(...children); }
  setAttribute(key, value) { this[key] = value; }
  addEventListener(event, callback) { this.listeners[event] = callback; }
  click() { return this.listeners.click?.(); }
}

const query = { dataset: "emu_archive", keyword: "CR400",
  filters: { bureau: "上海,北京", model: "CR400BF" }, columns: ["trainset_no", "model", "bureau"],
  sort_by: "trainset_no", sort_dir: "desc", limit: 2, format: "jsonl" };
const result = { schema_version: 2, card_id: "export:0", kind: "data_export", status: "success",
  dataset: "emu_archive", label: "动车组档案", format: "jsonl", mime: "application/x-ndjson",
  filename: "openrailfanai_emu_archive.jsonl", exported_rows: 2, total_matched: 78, truncated: true,
  query_params: query, inline_content: "", sources: ["local:dict.db:emu_archive"] };
assert.deepEqual(normalizeDisplayResults([result]), [result]);
const nodes = [];
globalThis.document = { createElement(tag) { const node = new Element(tag); nodes.push(node); return node; } };
const previousTimer = globalThis.setTimeout;
const previousCreate = URL.createObjectURL;
const previousRevoke = URL.revokeObjectURL;
const revoked = [];
let savedBlob;
URL.createObjectURL = blob => { savedBlob = blob; return "blob:local-export"; };
URL.revokeObjectURL = url => revoked.push(url);
globalThis.setTimeout = callback => { callback(); return 0; };
try {
  let request;
  const body = '{"trainset_no":"CR400BF-5001"}\n';
  const file = await downloadDataExport(result, "http://127.0.0.1:8000", async (url, options) => {
    request = { url, options };
    return new Response(body, { status: 200, headers: {
      "Content-Type": "application/x-ndjson", "X-Export-Filename": result.filename,
    } });
  });
  assert.equal(request.url, "http://127.0.0.1:8000/api/data-export/download");
  assert.equal(request.options.method, "POST");
  assert.deepEqual(JSON.parse(request.options.body), query);
  assert.equal(await savedBlob.text(), body);
  assert.equal(savedBlob.type, "application/x-ndjson");
  assert.equal(nodes.find(node => node.tagName === "a").download, result.filename);
  assert.deepEqual(revoked, ["blob:local-export"]);
  assert.deepEqual(file, { filename: result.filename, size_bytes: new TextEncoder().encode(body).length });
  await assert.rejects(downloadDataExport(result, "", async () =>
    new Response(JSON.stringify({ detail: "本地离线数据库尚未就绪" }), { status: 422 })), /尚未就绪/);
  await assert.rejects(downloadDataExport({ filename: result.filename }), /查询条件缺失/);
  await assert.rejects(downloadDataExport(result, "", async () =>
    new Response(body, { headers: { "X-Export-Filename": "../../wrong.csv" } })), /文件名无效/);

  let finish;
  let calls = 0;
  const card = renderDataExportCard(result, { apiBase: "http://127.0.0.1:8000", download: async (seen, base) => {
    calls++;
    assert.equal(seen, result);
    assert.equal(base, "http://127.0.0.1:8000");
    await new Promise(resolve => { finish = resolve; });
    return { filename: result.filename };
  } });
  const button = card.children.find(node => node.tagName === "button");
  const feedback = card.children.find(node => node.role === "status");
  assert.equal(button.disabled, false);
  assert.equal(button.style.minHeight, "44px");
  assert.match(card.children.map(node => node.textContent || "").join(" "), /命中 78 条 · 导出 2 条/);
  assert.match(card.children.map(node => node.textContent || "").join(" "), /相同筛选和排序/);
  const downloading = button.click();
  assert.equal(button.disabled, true);
  await button.click();
  assert.equal(calls, 1);
  finish();
  await downloading;
  assert.equal(button.disabled, false);
  assert.equal(feedback.hidden, false);
  assert.match(feedback.textContent, /已下载 openrailfanai_emu_archive.jsonl/);

  const failedCard = renderDataExportCard(result, { download: async () => { throw new Error("连接失败，请重试"); } });
  const retry = failedCard.children.find(node => node.tagName === "button");
  await retry.click();
  assert.equal(retry.disabled, false);
  assert.equal(failedCard.children.find(node => node.role === "status").textContent, "连接失败，请重试");
  const incomplete = renderDataExportCard({ ...result, query_params: null });
  assert.equal(incomplete.children.find(node => node.tagName === "button").disabled, true);
} finally {
  globalThis.setTimeout = previousTimer;
  URL.createObjectURL = previousCreate;
  URL.revokeObjectURL = previousRevoke;
}
console.log("[PASS] Data export cards preserve queries, download complete files, and expose retryable failures");
