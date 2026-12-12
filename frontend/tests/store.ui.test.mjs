// 离线加载完整 WebUI，通过真实按钮和消息事件验证会话冲突路径。
// node frontend/tests/store.ui.test.mjs
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
globalThis.crypto ??= webcrypto;

class Element {
  constructor(tag) {
    this.tag = tag;
    this.value = this.textContent = "";
    this.children = [];
    this.events = {};
    this.style = {};
    this.dataset = {};
    this.classes = new Set();
    this.classList = {
      contains: key => this.classes.has(key),
      add: key => this.classes.add(key),
      remove: key => this.classes.delete(key),
      toggle: (key, on) => on ? this.classes.add(key) : this.classes.delete(key),
    };
  }
  set className(value) { this.classes = new Set(value.split(/\s+/)); }
  set innerHTML(value) { this.replaceChildren(); this.textContent = value; }
  get childElementCount() { return this.children.length; }
  find(matches) {
    for (const child of this.children) {
      if (matches(child)) return child;
      const match = child.find(matches);
      if (match) return match;
    }
    return null;
  }
  querySelector(selector) {
    return this.find(node => selector.split(", ").some(s => s === node.tag ||
      (s.startsWith(".") && s.slice(1).split(".").every(cls => node.classes.has(cls)))));
  }
  button(label) {
    const match = this.find(node => node.tag === "button" &&
      (node.textContent === label || node.children.some(c => c.textContent === label)));
    assert.ok(match, "缺少按钮 " + label);
    return match;
  }
  addEventListener(event, callback) { this.events[event] = callback; }
  click() { assert.ok(!this.disabled); return this.events.click(); }
  setAttribute(key, value) { this[key] = value; }
  setSelectionRange() {}
  focus() {}
  append(...nodes) { nodes.forEach(node => this.appendChild(node)); }
  appendChild(node) { return this.insertBefore(node, null); }
  insertBefore(node, anchor) {
    if (node.parentElement) {
      const previous = node.parentElement.children;
      previous.splice(previous.indexOf(node), 1);
    }
    const index = anchor ? this.children.indexOf(anchor) : this.children.length;
    assert.ok(index >= 0, "insertBefore 目标必须是直接子节点");
    this.children.splice(index, 0, node);
    node.parentElement = this;
    return node;
  }
  replaceChild(node, previous) {
    const index = this.children.indexOf(previous);
    assert.ok(index >= 0, "replaceChild 目标必须是直接子节点");
    this.children[index] = node;
    node.parentElement = this;
    previous.parentElement = null;
  }
  replaceChildren(...nodes) {
    this.children.forEach(child => { child.parentElement = null; });
    this.children = [];
    this.append(...nodes);
  }
  removeChild(node) {
    assert.equal(node.parentElement, this);
    this.children.splice(this.children.indexOf(node), 1);
    node.parentElement = null;
  }
}

const elements = new Map();
function get(id) {
  if (!elements.has(id)) elements.set(id, new Element(id));
  return elements.get(id);
}
const ROWS = "railfan_conversations_v1", CURRENT = "railfan_current_conv_v1";
const disk = { [CURRENT]: "a", [ROWS]: JSON.stringify([
  { id: "a", title: "原会话", messages: [] }, { id: "b", title: "新会话", messages: [] },
]) };
const PREFIX = "railfan_memory_retraction_v1_";
const prior = { operation_id: "2c7b4692-4c56-4d21-81bf-67df09a84264", session_id: "prior", all_sources: true };
disk[PREFIX + prior.operation_id] = JSON.stringify(prior);
const rows = () => JSON.parse(disk[ROWS]);
function composeWrite(change) {
  const list = rows();
  change(list);
  disk[ROWS] = JSON.stringify(list);
}
let failWrite = false;
const bridge = {
  platform: () => "android",
  readState: () => JSON.stringify(disk),
  applyStatePatch(raw) {
    for (const [key, value] of Object.entries(JSON.parse(raw))) {
      if (value === null) delete disk[key]; else disk[key] = value;
    }
    return true;
  },
  applyConversationPatch(raw, expectedRows, expectedId) {
    if (failWrite) return "failed";
    if (disk[ROWS] !== expectedRows || disk[CURRENT] !== expectedId) return "stale";
    this.applyStatePatch(raw);
    return "ok";
  },
};
globalThis.document = {
  getElementById: get, querySelector: () => null, addEventListener() {},
  createElement: tag => new Element(tag), createTextNode: text => Object.assign(new Element("#text"), { textContent: text }),
  documentElement: new Element("html"), body: new Element("body"), visibilityState: "visible",
};
globalThis.location = { protocol: "http:", hash: "#/c/a" };
globalThis.history = { replaceState(_state, _title, hash) { location.hash = hash; } };
globalThis.window = { location, history, RailNative: bridge, addEventListener() {}, matchMedia: () => ({ matches: false }) };
globalThis.localStorage = { getItem: () => null, removeItem() {} };
globalThis.requestAnimationFrame = callback => setImmediate(callback);
globalThis.cancelAnimationFrame = clearImmediate;
const sent = [];
const retracted = [];
const log = [];
let memory = { enabled: true, advanced_enabled: true };
let onRetract = () => ({ ok: true, json: async () => ({ status: "retracted" }) });
let duringReply;
globalThis.fetch = async (url, options) => {
  if (url === "/api/providers") return { ok: true, json: async () => ({ llm_ready: true }) };
  if (url === "/api/memory/v2/settings") return { ok: true, json: async () => memory };
  if (url === "/api/memory/v2/sources/retract") {
    const operation = JSON.parse(options.body);
    retracted.push(operation);
    log.push("retract");
    return onRetract(operation);
  }
  if (url !== "/api/chat/stream") return { ok: false };
  log.push("chat");
  sent.push(JSON.parse(options.body));
  duringReply?.();
  const data = new TextEncoder().encode('data: {"type":"done","answer":"正常回答"}\n\n');
  let done = false;
  const reader = { async read() { if (done) return { done }; done = true; return { done: false, value: data }; } };
  return { ok: true, body: { getReader: () => reader } };
};

await import("../src/main.js");
const tick = () => new Promise(resolve => setImmediate(resolve));
await tick();
assert.deepEqual(retracted, [prior]);
assert.ok(!(PREFIX + prior.operation_id in disk));
console.log("[PASS] 启动时恢复上次退出前未确认的整会话撤回");
const chat = get("chat"), input = get("input"), send = get("send");
composeWrite(list => list.shift());
disk[CURRENT] = "b";
input.value = "未发送文字";
await send.click();
assert.equal(sent.length, 0);
assert.equal(input.value, "未发送文字");
assert.equal(location.hash, "#/c/b");
assert.match(get("toast").textContent, /已删除/);
console.log("[PASS] 原生删除会话后保留未发送输入并切换当前对话");

await send.click();
assert.equal(sent.length, 1);
assert.equal(sent[0].session_id, "b");
assert.equal(sent[0].memory_mode, "local");
assert.equal(sent[0].memory_source_id, rows()[0].messages[0].meta.message_id);
assert.equal(sent[0].memory_source_id, rows()[0].messages[0].id);
assert.equal(input.value, "");
assert.equal(rows()[0].messages[1].content, "正常回答");
console.log("[PASS] 在替代会话上可再次发送");

composeWrite(list => {
  list[0].messages[0].content = "已编辑";
  list[0].messages[1].content = "改后回答";
});
await chat.button("重新生成").click();
assert.equal(sent.length, 1);
assert.equal(rows()[0].messages[1].content, "改后回答");
assert.match(get("toast").textContent, /已有更新/);
console.log("[PASS] 提问改写后拒绝旧重生成");

await chat.button("重新生成").click();
assert.equal(sent.length, 2);
assert.equal(sent[1].message, "已编辑");
assert.equal(sent[1].memory_source_id, sent[0].memory_source_id);
assert.equal(retracted.length, 1);
assert.equal(rows()[0].messages[1].content, "正常回答");
console.log("[PASS] 最新问题可重新生成");

duringReply = () => composeWrite(list => {
  list[0].messages.at(-2).content = "原生新问题";
  list[0].messages.at(-1).content = "原生回复";
});
input.value = "旧问题";
await send.click();
duringReply = null;
assert.equal(rows()[0].messages.at(-1).content, "原生回复");
assert.equal(send["aria-label"], "发送");
console.log("[PASS] 流式期间改写问题，保留原生回复并结束忙碌状态");

await chat.button("编辑").click();
chat.querySelector("textarea").value = "编辑后问题";
composeWrite(list => list[0].messages.push({ role: "user", id: "q3", content: "原生新增" }));
await chat.button("发送").click();
assert.equal(input.value, "编辑后问题");
assert.equal(rows()[0].messages.at(-1).content, "原生新增");
assert.equal(sent.length, 3);
console.log("[PASS] 编辑冲突保留文案及另一端新增消息");

await chat.button("编辑").click();
chat.querySelector("textarea").value = "取消修改";
await chat.button("取消").click();
assert.equal(chat.querySelector("textarea"), null);
assert.equal(rows()[0].messages[0].content, "已编辑");
assert.equal(sent.length, 3);
console.log("[PASS] 取消内联编辑后恢复原问题");

await chat.button("编辑").click();
chat.querySelector("textarea").value = "再次发送的编辑";
failWrite = true;
await chat.button("发送").click();
assert.equal(sent.length, 3);
assert.equal(chat.querySelector("textarea").value, "再次发送的编辑");
assert.equal(rows()[0].messages.length, 5);
assert.match(get("toast").textContent, /保存失败/);
failWrite = false;
await chat.button("发送").click();
assert.equal(sent.length, 4);
assert.equal(sent[3].message, "再次发送的编辑");
assert.equal(sent[3].memory_source_id, sent[0].memory_source_id);
assert.deepEqual(log.slice(-2), ["retract", "chat"]);
assert.ok(retracted.at(-1).source_ids.includes(sent[2].memory_source_id));
assert.equal(rows()[0].messages.length, 2);
assert.equal(rows()[0].messages[1].content, "正常回答");
assert.equal(input.value, "编辑后问题");
console.log("[PASS] 保存失败保留编辑器，重试成功并保留原输入栏草稿");

onRetract = () => ({ ok: false, status: 403 });
await chat.button("编辑").click();
chat.querySelector("textarea").value = "需要先清除旧来源";
await chat.button("发送").click();
const blocked = retracted.at(-1);
assert.equal(sent.length, 4);
assert.match(chat.querySelector(".connection-error-copy").textContent, /本机服务授权/);
assert.deepEqual(JSON.parse(disk[PREFIX + blocked.operation_id]), blocked);
assert.deepEqual(blocked.source_ids, [sent[3].memory_source_id]);
console.log("[PASS] 授权失败不发送替换问题，保留原请求以便重试");

onRetract = () => ({ ok: true, json: async () => ({ status: "unexpected" }) });
await chat.button("重新生成").click();
assert.equal(sent.length, 4);
assert.deepEqual(retracted.at(-1), blocked);
assert.ok(disk[PREFIX + blocked.operation_id]);
onRetract = () => ({ ok: true, json: async () => ({ status: "unchanged" }) });
await chat.querySelector(".connection-retry").click();
await tick();
assert.deepEqual(retracted.at(-1), blocked);
assert.ok(!(PREFIX + blocked.operation_id in disk));
assert.equal(sent.length, 5);
assert.equal(sent[4].message, "需要先清除旧来源");
assert.deepEqual(log.slice(-2), ["retract", "chat"]);
console.log("[PASS] 异常回执按同一操作标识重试，确认后才重新发起聊天");

memory = { enabled: false, advanced_enabled: false };
let finishRetraction;
onRetract = () => new Promise(resolve => { finishRetraction = resolve; });
await chat.button("编辑").click();
chat.querySelector("textarea").value = "不使用记忆的普通消息";
await chat.button("发送").click();
assert.equal(sent.length, 6);
assert.equal(sent[5].memory_mode, "off");
assert.ok(disk[PREFIX + retracted.at(-1).operation_id]);
finishRetraction({ ok: true, json: async () => ({ status: "retracted" }) });
await tick();
assert.ok(!(PREFIX + retracted.at(-1).operation_id in disk));
console.log("[PASS] 记忆关闭时后台撤回不会阻塞普通发送");

onRetract = () => ({ ok: true, json: async () => ({ status: "retracted" }) });
async function deleteCurrent() {
  get("conv-list").querySelector(".conv-item.active").events.contextmenu({ preventDefault() {} });
  assert.match(document.body.querySelector("p").textContent, /仅由本对话形成的自动记忆也会撤回/);
  document.body.button("删除").click();
  await tick();
}
const requests = retracted.length;
failWrite = true;
await deleteCurrent();
assert.equal(retracted.length, requests);
assert.equal(disk[CURRENT], "b");
assert.equal(rows()[0].messages.length, 2);
failWrite = false;
await deleteCurrent();
assert.equal(retracted.length, requests + 1);
assert.equal(retracted.at(-1).session_id, "b");
assert.equal(retracted.at(-1).all_sources, true);
assert.notEqual(disk[CURRENT], "b");
assert.equal(location.hash, "#/c/" + disk[CURRENT]);
assert.ok(!Object.keys(disk).some(key => key.startsWith(PREFIX)));
console.log("[PASS] 删除弹窗说明自动记忆范围，删除提交成功后才撤回全部来源");
process.exit(0);
