// RailFanAI · store.js 的**原生桥**路径测试（接 Android 应用时走的那条）。
//
// 要钉住的核心结论只有一条：**换源之后数据还在**。
//
// 背景：WebView 的 localStorage 按「源」隔离，而源里含端口。后端端口一变
// （上次的端口被别的 App 占了就换），整个应用在浏览器眼里就是另一个站点，
// 对话/配置/记住的 Key 全部读不到。所以接了原生桥时，状态必须落进应用私有文件。
// 这里用"清空 localStorage + 重新 import 模块"来模拟那次换源。
//
// 用法：node frontend/tests/store.native.test.mjs
// 说明：必须在 import store.js **之前**把 window.RailNative 打好桩 ——
//       native.js 是在模块求值时决定"有没有桥"的。
import { createHash, webcrypto } from "node:crypto";
globalThis.crypto ??= webcrypto;

const mem = new Map();
globalThis.localStorage = {
  getItem: (k) => (mem.has(k) ? mem.get(k) : null),
  setItem: (k, v) => mem.set(k, String(v)),
  removeItem: (k) => mem.delete(k),
};

// store.js 会碰 document（主题开关）与 addEventListener（切后台时补写）。
// 给一个最小桩即可 —— 这里要验的是持久化，不是 DOM。
globalThis.document = {
  documentElement: { setAttribute() {} },
  querySelector: () => null,
  addEventListener() {},
  visibilityState: "visible",
};

// ---- 原生桥打桩 ----
const bridgeState = { json: "" };        // 相当于应用私有目录里的 state.json
const vault = new Map();                 // 相当于 Android Keystore 里的密文
globalThis.window = {
  addEventListener() {},                 // store.js 注册 pagehide 用
  RailNative: {
    platform: () => "android",
    readState: () => bridgeState.json,
    writeState: (j) => { bridgeState.json = String(j); },
    secureAvailable: () => true,
    // 存的是密文、取的时候解密 —— 与 Android Keystore 那侧一致。
    // （第一版桩直接返回密文，测出来的是"Key 取不回"，那是桩错、不是代码错。）
    secureGet: (id) => {
      const c = vault.get(id);
      return c ? c.slice(4) : "";
    },
    securePut: (id, v) => { v ? vault.set(id, "enc:" + v) : vault.delete(id); },
    secureRemove: (id) => vault.delete(id),
  },
};

const STORE_URL = new URL("../src/store.js", import.meta.url).href;
const { store, persistence } = await import(STORE_URL);

let pass = 0, fail = 0;
const ok = (cond, msg) => { cond ? (pass++, console.log("[PASS] " + msg)) : (fail++, console.log("[FAIL] " + msg)); };

ok(persistence.kind === "native", "有桥时用的是原生存储：" + persistence.kind);

store.load();
const c = store.current();
store.addMessage(c.id, { role: "user", content: "京沪高铁经过哪些站？" });
store.setTheme("light");
persistence.flushNow();
ok(bridgeState.json.includes("京沪高铁"), "对话已写入原生存储");

// ---- 换源：清空 localStorage + 丢掉模块缓存重新加载 ----
mem.clear();
const m2 = await import(STORE_URL + "?origin=2");
const s2 = m2.store;
s2.load();
ok(s2.conversations.length === 1, "换源后对话仍在：" + s2.conversations.length + " 个");
ok((s2.conversations[0].messages[0] || {}).content === "京沪高铁经过哪些站？",
   "换源后消息内容完好");
ok(s2.theme() === "light", "换源后主题仍在");

// ---- Key 必须走密钥库，明文文档里不许出现 ----
const { store: s3, persistence: p3 } = await import(STORE_URL + "?origin=3");
s3.load();
s3.setLlmRemember(true);
s3.upsertLlmEntry({ id: "deepseek", label: "DeepSeek", base_url: "https://api.deepseek.com",
                    model: "deepseek-chat", api: "", key: "sk-绝密-123", custom: false });
p3.flushNow();
ok(!bridgeState.json.includes("sk-绝密-123"), "明文状态文档里不含 API Key");
ok(vault.get("deepseek") === "enc:sk-绝密-123", "Key 已存进密钥库（加密）");

const m4 = await import(STORE_URL + "?origin=4");
m4.store.load();
ok(m4.store.llmKey("deepseek") === "sk-绝密-123", "重载后 Key 能从密钥库取回");
ok(m4.store.activeLlmEntry().model === "deepseek-chat", "供应商其余字段照常持久化");

// ---- 取消勾选"记住 Key"要真的删掉 ----
m4.store.setLlmRemember(false);
m4.persistence.flushNow();
ok(!vault.has("deepseek"), "取消勾选后密钥库里的副本被删除");
ok(!bridgeState.json.includes("sk-绝密-123"), "取消勾选后明文里依然没有 Key");

// ---- 删条目 / 清空也要连密钥库一起清 ----
m4.store.setLlmRemember(true);
m4.store.upsertLlmEntry({ id: "kimi", label: "Kimi", base_url: "https://api.moonshot.cn/v1",
                          model: "kimi-k2", api: "", key: "sk-kimi", custom: false });
m4.persistence.flushNow();
ok(vault.has("kimi"), "新增条目后密钥库里有它");
m4.store.removeLlmEntry("kimi");
ok(!vault.has("kimi"), "删除条目后密钥库里的副本也删了");

// 新桥按修改键合并；WebView 的旧缓存不能覆盖原生端随后写入的会话和未知字段。
const patches = [];
window.RailNative.applyStatePatch = raw => {
  const patch = JSON.parse(raw);
  patches.push(patch);
  const latest = JSON.parse(bridgeState.json || "{}");
  for (const [key, value] of Object.entries(patch)) {
    if (value === null) delete latest[key]; else latest[key] = value;
  }
  bridgeState.json = JSON.stringify(latest);
  return true;
};
const patched = await import(STORE_URL + "?patched=1");
patched.store.load();
const nativeUpdate = JSON.parse(bridgeState.json);
nativeUpdate.railfan_conversations_v1 = JSON.stringify([{ id: "native-conversation", messages: [{role: "user", content: "原生新消息"}] }]);
nativeUpdate.native_unknown = "keep";
bridgeState.json = JSON.stringify(nativeUpdate);
patched.store.setTheme("dark");
patched.persistence.flushNow();
const merged = JSON.parse(bridgeState.json);
ok(merged.railfan_conversations_v1.includes("原生新消息") && merged.native_unknown === "keep", "WebView主题补丁保留原生并发会话与未知字段");
ok(patches.length === 1 && Object.keys(patches[0]).join() === "railfan_theme", "新桥只提交实际修改的状态键");
patched.store.clearLlm();
patched.persistence.flushNow();
ok(!Object.hasOwn(JSON.parse(bridgeState.json), "railfan_llm_v1"), "补丁 null 删除指定状态键");
const applyPatch = window.RailNative.applyStatePatch;
window.RailNative.applyStatePatch = () => false;
patched.store.setTheme("light");
const warn = console.warn;
try {
  console.warn = () => {};
  patched.persistence.flushNow();
} finally { console.warn = warn; }
ok(JSON.parse(bridgeState.json).railfan_theme === "dark", "失败的原生补丁保留已提交状态");
window.RailNative.applyStatePatch = applyPatch;
patched.persistence.flushNow();
ok(JSON.parse(bridgeState.json).railfan_theme === "light", "原生合并失败后仍保留待写数据供重试");

// 旧桥兼容也先读取最新文档，合并本次修改键后再提交。
delete window.RailNative.applyStatePatch;
const legacy = await import(STORE_URL + "?legacy-merge=1");
legacy.store.load();
const latestLegacy = JSON.parse(bridgeState.json);
latestLegacy.external_setting = "new";
bridgeState.json = JSON.stringify(latestLegacy);
legacy.store.setTheme("light");
legacy.persistence.flushNow();
ok(JSON.parse(bridgeState.json).external_setting === "new", "旧桥兼容写入保留缓存读取后的无关字段");

// 当前 Android 桥在锁内核对本次写入所依据的会话和当前指针。
// 在读取与提交之间故意交错 Compose 写入，触发两次连续失配。
const ROWS = "railfan_conversations_v1", CURRENT = "railfan_current_conv_v1";
const bridge = window.RailNative;
const savedState = () => JSON.parse(bridgeState.json);
const savedRows = () => JSON.parse(savedState()[ROWS]);
const saved = id => savedRows().find(row => row.id === id);
const createRow = (id, extra = {}) => ({
  id, createdAt: 1, updatedAt: 2, title: "行程 " + id, titleAuto: true, messages: [], ...extra,
});
const composeWrite = update => {
  const state = savedState();
  const rows = JSON.parse(state[ROWS]);
  update(state, rows);
  state[ROWS] = JSON.stringify(rows);
  bridgeState.json = JSON.stringify(state);
};
let attempts = 0;
let intercept;
bridge.applyStatePatch = applyPatch;
bridge.applyConversationPatch = (raw, expectedRows, expectedId) => {
  attempts++;
  intercept?.(attempts);
  const doc = savedState();
  if (expectedRows !== (doc[ROWS] || "") || expectedId !== (doc[CURRENT] || "")) return "stale";
  return applyPatch(raw) ? "ok" : "failed";
};
const userMessage = {
  id: "native-source", createdAt: 11, role: "user", content: "京沪高铁",
  meta: { message_id: "native-source", request_ref: "stored-reference", attachment_input: true },
};
const originalRows = [
  createRow("a", {
    messages: [
      userMessage,
      { id: "response", role: "assistant", content: "历史回复", meta: { usage: { total_tokens: 12 }, thinking: "x".repeat(4200) } },
    ],
    totalTokens: 20, titleTokens: 8, titleGenerated: true, draft: "旧草稿", unknown: { native: true },
  }),
  createRow("b"), createRow("c"), createRow("d"),
  ...Array.from({ length: 105 }, (_, i) => createRow("old-" + i)),
];
bridgeState.json = JSON.stringify({ [ROWS]: JSON.stringify(originalRows), [CURRENT]: "a", unrelated: "原生设置" });
const concurrent = await import(STORE_URL + "?concurrent=1");
const web = concurrent.store.load();
web.rename("b", "Web 侧重命名");
web.remove("d");
const freshId = web.create().id;
web.addMessage("a", { role: "user", content: "Web 追加提问" });
const streamed = web.addMessage("a", { role: "assistant", content: "生成中", meta: { streaming: true } });
const streamingIndex = web.get("a").messages.length - 1;
const refs = {};
refs.element = refs; // 对话渲染临时对象不属于 JSON 文档。
web.get("a").messages[1]._refs = refs;
ok(web.save() === "ok", "循环 DOM 引用不会造成历史裁剪");
attempts = 0;
intercept = attempt => {
  if (attempt === 1) composeWrite((doc, rows) => {
    rows.splice(rows.findIndex(row => row.id === "c"), 1);
    const a = rows.find(row => row.id === "a");
    a.title = "原生手动标题";
    a.titleAuto = false;
    a.draft = "原生新草稿";
    a.draftAttachment = { id: "token-ref" };
    a.messages.push({ id: "other", role: "assistant", content: "原生追加回答", meta: { usage: { total_tokens: 3 } } });
    a.totalTokens += 3;
    rows.unshift(createRow("native-added"));
    doc[CURRENT] = "native-added";
  });
  if (attempt === 2) composeWrite((doc, rows) => {
    rows.find(row => row.id === "b").messages.push({ id: "bridged", role: "user", content: "同会话追加" });
    doc.other_writer = 7;
  });
};
concurrent.persistence.flushNow();
intercept = null;
ok(attempts === 3, "两次 CAS 失配后使用最新快照提交");
ok(saved(freshId) && saved("native-added") && !saved("c") && !saved("d"), "原生和 Web 各自新增、删除的会话一起生效");
ok(savedRows().length === originalRows.length && saved("old-104"), "WebView 保存不裁减第 101 条以后的原生会话");
ok(savedState()[CURRENT] === "native-added" && savedState().other_writer === 7, "并发切换保持已提交的原生选择和未知设置");
ok(saved("b").title === "Web 侧重命名" && saved("b").messages[0].content === "同会话追加", "同一会话可合并新消息和另一端改名");
ok(saved("a").title === "原生手动标题" && saved("a").draft === "原生新草稿" && saved("a").draftAttachment.id === "token-ref",
   "原生命名、草稿与附件引用不被 Web 追加覆盖");
ok(JSON.stringify(saved("a").messages[0]) === JSON.stringify(userMessage) &&
   saved("a").messages[1].meta.thinking.length === 4200 && saved("a").unknown.native &&
   !bridgeState.json.includes("_refs"), "保留记忆标识、原生消息字段和未知字段，排除临时 DOM 引用");
ok(saved("a").messages.map(row => row.content).join("|") === "京沪高铁|历史回复|原生追加回答|Web 追加提问|生成中",
   "同会话独立追加按提交顺序各保存一次");
web.updateMessage("a", streamingIndex, { content: "完成回复", meta: { usage: { prompt_tokens: 3, completion_tokens: 4 } } });
concurrent.persistence.flushNow();
ok(saved("a").messages.length === 5 && saved("a").messages.at(-1).id === streamed.id &&
   saved("a").messages.at(-1).content === "完成回复" && saved("a").totalTokens === 30,
   "流式回答按消息 ID 更新，不替换错位的原生消息或重复计算用量");
composeWrite((_, rows) => { rows.find(row => row.id === "a").messages.at(-1).content = "原生已编辑"; });
web.updateMessage("a", streamingIndex, { content: "晚到的改写" });
concurrent.persistence.flushNow();
ok(saved("a").messages.at(-1).content === "原生已编辑", "双方改写同一条消息时保留已提交版本");
composeWrite((_, rows) => { rows.find(row => row.id === "a").messages.pop(); });
web.updateMessage("a", streamingIndex, { content: "迟到的流式内容" });
concurrent.persistence.flushNow();
ok(saved("a").messages.length === 4 && !bridgeState.json.includes("迟到的流式内容"), "已截断消息不会被流式重试复活");
web.setCurrent("b");
concurrent.persistence.flushNow();
ok(savedState()[CURRENT] === "b", "一次并发切换冲突不会锁住后续正常的切换操作");
composeWrite((_, rows) => { rows.splice(rows.findIndex(row => row.id === "a"), 1); });
web.rename("a", "不应复活");
web.rename("b", "另一个修改");
concurrent.persistence.flushNow();
ok(!saved("a") && saved("b").title === "另一个修改", "已删除会话不复活，其他修改正常提交");
const keptId = savedState()[CURRENT];
const truncating = await import(STORE_URL + "?concurrent=2");
truncating.store.load();
truncating.store.truncate("b", 0);
composeWrite((_, rows) => { rows.find(row => row.id === "b").messages.push({ id: "tail", content: "原生新消息", role: "user" }); });
truncating.persistence.flushNow();
ok(saved("b").messages.length === 1 && saved("b").messages[0].id === "tail", "截断只移除 Web 已见的消息，不误删另一端的新增");
ok(savedState()[CURRENT] === keptId, "后台持久化不重置并发切换后的当前会话");

const workingGuard = bridge.applyConversationPatch;
let failedAttempts = 0;
bridge.applyConversationPatch = () => { failedAttempts++; return "stale"; };
truncating.store.rename("b", "等待下一次重试");
try {
  console.warn = () => {};
  truncating.persistence.flushNow();
} finally { console.warn = warn; }
ok(failedAttempts === 4 && saved("b").title !== "等待下一次重试", "持续写入冲突只做有界重试，不强行覆盖");
bridge.applyConversationPatch = workingGuard;
truncating.persistence.flushNow();
ok(saved("b").title === "等待下一次重试", "持续冲突后仍能重试未提交操作");

// 使用与真实发送、内联编辑、重生成和流式落盘相同的入口，覆盖现行桥和两种旧桥。
async function checkTurns(kind) {
  const original = bridgeState.json;
  const reset = () => {
    bridgeState.json = JSON.stringify({ [ROWS]: JSON.stringify([
      createRow("a", { messages: [userMessage, { role: "assistant", content: "原回答" }] }),
      createRow("b"),
    ]), [CURRENT]: "a" });
  };
  reset();
  const page = await import(STORE_URL + "?turn=" + kind);
  const chat = page.store.load();
  const removeCurrent = () => composeWrite((doc, rows) => {
    rows.shift();
    doc[CURRENT] = "b";
  });
  if (kind === "cas") intercept = () => { intercept = null; removeCurrent(); };
  else removeCurrent();
  const removed = await chat.beginTurn("a", { text: "暂未发送" });
  ok(removed.status === "deleted" && chat.currentId === "b" && !chat.get("a") &&
     saved("b").messages.length === 0, kind + " 原对话被删除时拒绝本次发送，刷新当前选择");
  const next = await chat.beginTurn("b", { text: "确认后重发" });
  ok(next.status === "ok" && saved("b").messages.map(m => m.content).join("|") === "确认后重发|" &&
     saved("b").messages[1].id === next.replyId && saved("b").messages[0].id === next.memorySourceId &&
     saved("b").messages[0].meta.message_id === next.memorySourceId, kind + " 再发送时提问、来源与占位回复已同时落盘");
  composeWrite((_, rows) => {
    rows[0].draft = "原生草稿";
    rows[0].messages.push({ id: "other", role: "user", content: "另一问题" });
  });
  const partial = chat.updateMessage("b", 1, { replyId: next.replyId, content: "部分回答" });
  ok(partial === "ok" && saved("b").messages[1].content === "部分回答" &&
     saved("b").messages[2].id === "other" && saved("b").draft === "原生草稿",
     kind + " 可以更新仍与原问题相邻的占位回复，保留并发追加与草稿");
  composeWrite((_, rows) => { rows[0].messages[0].content = "另一端编辑了同一问题"; });
  const conflict = chat.updateMessage("b", 1, { replyId: next.replyId, content: "迟到的回答" });
  ok(conflict === "changed" && saved("b").messages[1].content === "部分回答" &&
     chat.current().messages[0].content === "另一端编辑了同一问题",
     kind + " 仅问题变更、占位回复仍在时也拒绝串答");

  reset();
  const page2 = await import(STORE_URL + "?turn-replay=" + kind);
  const replay = page2.store.load();
  const expected = replay.current().messages;
  composeWrite((_, rows) => {
    rows[0].messages[0].meta.request_ref = "replacement";
    rows[0].messages[1].content = "新回答";
  });
  const stale = await replay.beginTurn("a", { replaceIndex: 0, expected });
  ok(stale.status === "changed" && saved("a").messages.length === 2 &&
     saved("a").messages[1].content === "新回答", kind + " 重生成不挂接到已改写的同 ID 提问");
  const editing = replay.current().messages;
  composeWrite((_, rows) => { rows[0].messages.push({ id: "end", role: "user", content: "新增问题" }); });
  const edit = await replay.beginTurn("a", { replaceIndex: 0, expected: editing, text: "编辑草稿" });
  page2.persistence.flushNow();
  ok(edit.status === "changed" && saved("a").messages.at(-1).id === "end" &&
     !bridgeState.json.includes("编辑草稿") && !page2.pendingMemoryRetractions().length,
     kind + " 冲突编辑不会截断另一端刚追加的内容、误撤来源或被定时补写");
  const regenerated = await replay.beginTurn("a", { replaceIndex: 0, expected: replay.current().messages });
  ok(regenerated.status === "ok" && saved("a").messages.length === 2 &&
     saved("a").messages[0].meta.request_ref === "replacement" && saved("a").messages[1].meta.streaming,
     kind + " 最新快照可重生成且保留原生问题的附件和记忆来源");
  const [operation] = page2.pendingMemoryRetractions();
  const prefix = "railfan_memory_retraction_v1_";
  ok(regenerated.memorySourceId === "native-source" && operation.session_id === "a" &&
     operation.source_ids.join() === createHash("sha256").update("a\n新增问题").digest("hex"),
     kind + " 仅撤回截断的旧消息摘要");
  if (kind === "cas") ok(!!patches.at(-1)[ROWS] && !!patches.at(-1)[prefix + operation.operation_id],
     "会话变更与撤回操作在同一原生补丁中提交");
  const peerId = "44ad858e-090a-4e10-8954-4fd27ccf3d35";
  composeWrite(doc => { doc[prefix + peerId] = JSON.stringify({ operation_id: peerId, session_id: "peer", all_sources: true }); });
  page2.confirmMemoryRetraction(operation.operation_id);
  ok(page2.pendingMemoryRetractions().map(item => item.operation_id).join() === peerId,
     kind + " 确认本操作不会清除原生端同时新增的任务");
  removeCurrent();
  const late = replay.updateMessage("a", 1, { replyId: regenerated.replyId, content: "晚到" });
  page2.persistence.flushNow();
  ok(late === "deleted" && replay.currentId === "b" && !saved("a") && saved("b").messages.length === 0,
     kind + " 流式期间整会话删除不会复活或污染替代会话");
  if (kind === "cas") {
    bridge.applyConversationPatch = () => "failed";
    const failure = await replay.beginTurn("b", { text: "保存失败" });
    const deletion = replay.remove("b");
    bridge.applyConversationPatch = workingGuard;
    page2.persistence.flushNow();
    ok(failure.status === "failed" && replay.current().messages.length === 0 &&
       saved("b").messages.length === 0, "写入失败时回滚待发送消息，不遗留流式占位");
    ok(deletion === "failed" && page2.pendingMemoryRetractions().length === 1 &&
       replay.currentId === "b", "删除失败保留原会话且不登记整会话撤回");
  }
  const deleted = replay.remove("b");
  const all = page2.pendingMemoryRetractions().find(item => item.session_id === "b");
  ok(deleted === "ok" && !saved("b") && savedState()[CURRENT] === replay.currentId &&
     all?.all_sources === true && !("source_ids" in all), kind + " 显式删除最后会话时同步登记全量来源撤回");
  if (kind === "cas") ok(!!patches.at(-1)[ROWS] && !!patches.at(-1)[CURRENT] &&
     !!patches.at(-1)[prefix + all.operation_id], "删除、当前选择及撤回操作由同一次原生提交完成");
  bridgeState.json = original;
}

await checkTurns("cas");
for (const kind of ["patch", "whole"]) {
  delete bridge.applyConversationPatch;
  if (kind === "whole") delete bridge.applyStatePatch;
  const oldBridge = await import(STORE_URL + "?concurrent=" + kind);
  oldBridge.store.load();
  oldBridge.store.rename("b", "兼容-" + kind);
  composeWrite((_, rows) => rows.unshift(createRow("native-" + kind)));
  oldBridge.persistence.flushNow();
  ok(saved("native-" + kind) && saved("b").title === "兼容-" + kind, "旧桥也先按会话合并再写入 " + kind);
  await checkTurns(kind);
}

bridgeState.json = JSON.stringify({ [ROWS]: "[{", [CURRENT]: "unreadable" });
const malformed = await import(STORE_URL + "?malformed=1");
malformed.store.load();
malformed.persistence.flushNow();
ok(malformed.store.save() === "failed" && savedState()[ROWS] === "[{", "无法解析的原生会话保持原样");

// 迁移旧 WebView 时，绝不能把 legacy keys 字典复制进普通的 state.json。
const PROVIDER = "railfan_llm_v1";
bridgeState.json = "{}";
mem.clear();
vault.clear();
mem.set(PROVIDER, JSON.stringify({ provider: "old", model: "v1", rememberKey: true, keys: { old: "secret-old" } }));
const recovered = await import(STORE_URL + "?legacy-key=1");
recovered.store.load();
recovered.persistence.flushNow();
ok(vault.get("old") === "enc:secret-old" && recovered.store.llmKey("old") === "secret-old" &&
   !mem.get(PROVIDER).includes("secret-old") && !bridgeState.json.includes("secret-old"),
   "旧浏览器配置迁入原生密钥库，两份普通文档都清除明文");
bridgeState.json = "{}";
mem.clear();
vault.clear();
mem.set(PROVIDER, JSON.stringify({ entries: [
  { id: "remember", key: "secret-one", remember_key: true },
  { id: "session", key: "secret-two", remember_key: false },
], activeId: "session", rememberKey: false }));
const mixedSettings = await import(STORE_URL + "?legacy-key=2");
mixedSettings.store.load();
mixedSettings.store.setActiveLlm("session");
mixedSettings.store.upsertLlmEntry({ id: "session", key: "secret-three" });
mixedSettings.persistence.flushNow();
ok(vault.get("remember") === "enc:secret-one" && !vault.has("session") &&
   mixedSettings.store.llmKey("session") === "secret-three" && !bridgeState.json.includes("secret-"),
   "切换、修改供应商时保留原生端逐家记住的选择");
const restoredMixed = await import(STORE_URL + "?legacy-key=3");
ok(restoredMixed.store.llmKey("remember") === "secret-one" && restoredMixed.store.llmKey("session") === "",
   "原生按供应商恢复 Key，未勾选的 Key 仅在当次页面有效");
restoredMixed.store.setLlmRemember(false);
restoredMixed.persistence.flushNow();
ok(!vault.has("remember") && !JSON.parse(savedState()[PROVIDER]).entries.some(entry => entry.remember_key),
   "显式关闭全局记住会同步清除单独的记住标记和密钥");

bridgeState.json = "{}";
mem.clear();
bridge.secureAvailable = () => false;
mem.set(PROVIDER, JSON.stringify({ provider: "legacy", rememberKey: true, keys: { legacy: "temp-secret" } }));
const unavailable = await import(STORE_URL + "?legacy-key=4");
unavailable.store.load();
unavailable.persistence.flushNow();
ok(unavailable.store.llmKey("legacy") === "temp-secret" && !vault.has("legacy") &&
   !bridgeState.json.includes("temp-secret") && !mem.get(PROVIDER).includes("temp-secret"),
   "密钥库不可用时迁移只保留会话内存");

console.log("结果：" + pass + " 通过 / " + fail + " 失败");
process.exit(fail ? 1 : 0);
