// 用 localStorage 打桩，直接验证 store.js 的会话管理逻辑
import { createHash, webcrypto } from "node:crypto";
globalThis.crypto ??= webcrypto;
const mem = new Map();
globalThis.localStorage = {
  get length() { return mem.size; },
  key: index => [...mem.keys()][index] ?? null,
  getItem: (k) => (mem.has(k) ? mem.get(k) : null),
  setItem: (k, v) => mem.set(k, String(v)),
  removeItem: (k) => mem.delete(k),
};
// 预置一个"老版本自动写入的 dark"：旧代码每次启动都执行 setTheme(theme())，
// 而 theme() 未设置时返回 "dark"，于是每个用过旧版的设备都躺着一条 dark。
// 这一条必须在 import store.js **之前**放进去（后端在模块加载时就定型了）。
mem.set("railfan_theme", "dark");
// 用法：node frontend/tests/store.test.mjs（也可由 backend/tests/test_frontend_store.py 调用）
import { fileURLToPath } from "node:url";
import path from "node:path";
const HERE = path.dirname(fileURLToPath(import.meta.url));
const STORE_URL = new URL("../src/store.js", import.meta.url).href;
const { store } = await import(STORE_URL);

let pass = 0, fail = 0;
const ok = (cond, msg) => { cond ? (pass++, console.log("[PASS] " + msg)) : (fail++, console.log("[FAIL] " + msg)); };

store.load();
ok(store.conversations.length === 1, "首次载入自动创建一个空对话");
const c1 = store.current();

store.addMessage(c1.id, { role: "user", content: "G1 今天由哪组动车组担当？" });
store.addMessage(c1.id, { role: "assistant", content: "由 CR400BFA-5159 担当。",
  meta: { intent: "emu_routing（车组交路查询）", sources: ["https://api.rail.re/train/G1"],
          thinking: "x".repeat(9000), processLogs: Array.from({length: 200}, (_, i) => "log" + i) } });
ok(store.get(c1.id).title.startsWith("G1 今天"), "首条用户消息自动命名对话：" + store.get(c1.id).title);
ok(store.get(c1.id).messages.length === 2, "消息已写入（2 条）");
const am = store.get(c1.id).messages[1].meta;
ok(am.thinking.length <= 4001, "超长 thinking 被压缩到 " + am.thinking.length + " 字");
ok(am.processLogs.length <= 60, "超长 processLogs 被裁剪到 " + am.processLogs.length + " 行");
ok(am.sources[0].includes("rail.re"), "来源被保留");

// 新对话不再覆盖旧对话（核心诉求）
const c2 = store.create();
ok(store.conversations.length === 2, "「新对话」创建新会话而不是覆盖：" + store.conversations.length + " 个");
ok(store.currentId === c2.id, "当前对话切到新会话");
ok(store.get(c1.id).messages.length === 2, "旧对话内容完好（未被清空）");

// 切换 / 重命名 / 删除
store.setCurrent(c1.id);
ok(store.current().id === c1.id, "切换回旧对话成功");
store.rename(c2.id, "我的第二条对话");
ok(store.get(c2.id).title === "我的第二条对话", "重命名生效");
store.addMessage(c2.id, { role: "user", content: "北京到上海走哪条线路？" });
ok(store.get(c2.id).title === "我的第二条对话", "手动命名后不再被自动改名");

store.remove(c2.id);
ok(store.conversations.length === 1 && !store.get(c2.id), "删除对话生效");
ok(store.currentId === c1.id, "删除非当前对话后当前指针不变");

// 截断（编辑重发/重新生成）
const before = store.get(c1.id).messages.length;
store.truncate(c1.id, 1);
ok(store.get(c1.id).messages.length === 1 && before === 2, "truncate 丢弃后续消息");

// 搜索
store.addMessage(c1.id, { role: "user", content: "明天北京到上海的高铁余票" });
ok(store.search("余票").length === 1, "按关键字搜索命中 1 个对话");
ok(store.search("不存在的词").length === 0, "无匹配返回空");

// 持久化：重新 load 应从 localStorage 恢复
const idsBefore = store.conversations.map((c) => c.id);
store.save();
delete globalThis.__store;
const fresh = await import(STORE_URL + "?fresh=1");
fresh.store.load();
ok(fresh.store.conversations.length === 1 && fresh.store.conversations[0].id === idsBefore[0],
   "重新载入后从 localStorage 恢复同一对话");
ok(fresh.store.get(idsBefore[0]).messages.length === 2, "消息内容也恢复（2 条）");

// 容量保护：超过 100 个对话时裁剪
for (let i = 0; i < 130; i++) fresh.store.create();
ok(fresh.store.conversations.length <= 100, "对话数量被限制在 100 以内：" + fresh.store.conversations.length);

// 累计 token：**按当前对话算**，不是全局计数器。
// 旧实现把它累加成一个不受对话约束的全局值，于是新开对话不归零、删消息也不减少 ——
// 而用户读这个数是在问"我现在这段对话花了多少"。这里把新语义钉死。
{
  const conv = fresh.store.current();
  fresh.store.addMessage(conv.id, { role: "user", content: "q1" });
  fresh.store.addMessage(conv.id, {
    role: "assistant", content: "a1", meta: { usage: { total_tokens: 1000, prompt_tokens: 800, completion_tokens: 200 } },
  });
  ok(fresh.store.totalTokens() === 1000, "用量按当前对话的消息求和：" + fresh.store.totalTokens());

  fresh.store.addMessage(conv.id, { role: "user", content: "q2" });
  fresh.store.addMessage(conv.id, {
    role: "assistant", content: "a2", meta: { usage: { total_tokens: 234, prompt_tokens: 200, completion_tokens: 34 } },
  });
  ok(fresh.store.totalTokens() === 1234, "多轮累加：" + fresh.store.totalTokens());

  // 新开一个对话必须归零（旧实现在这里会继续往上涨）
  const c2 = fresh.store.create();
  ok(fresh.store.totalTokens() === 0, "新对话归零（旧全局计数器在这里会继续累加）");

  // 删消息要能跟着减（旧实现只增不减）
  fresh.store.setCurrent(conv.id);
  fresh.store.truncate(conv.id, 2);
  ok(fresh.store.totalTokens() === 1000, "截断消息后合计跟着减少：" + fresh.store.totalTokens());

  // 没有 usage 的消息不能把合计变成 NaN
  fresh.store.addMessage(conv.id, { role: "assistant", content: "无用量", meta: {} });
  ok(fresh.store.totalTokens() === 1000, "缺 usage 的消息按 0 计，不污染合计");
  fresh.store.remove(c2.id);
}

// ---------- LLM 供应商（BYOK）----------
// 关键约束：**未勾选"记住 Key"时，Key 绝不落盘**（隐私红线，改了必须在这里失败）
const LS_LLM = "railfan_llm_v1";
fresh.store.setLlmRemember(false);
fresh.store.upsertLlmEntry({ id: "deepseek", label: "DeepSeek",
  base_url: "https://api.deepseek.com", model: "deepseek-flash", key: "sk-should-not-persist" });
ok(fresh.store.llmKey("deepseek") === "sk-should-not-persist", "同一会话内可读到 Key（内存）");
ok(!String(mem.get(LS_LLM) || "").includes("sk-should-not-persist"),
   "未勾选「记住 Key」时 Key 不落盘");
ok(String(mem.get(LS_LLM) || "").includes("deepseek"), "供应商条目本身照常持久化");
ok(fresh.store.llm().activeId === "deepseek", "第一条添加的条目自动成为当前使用");

// 多条目：新增 / 切换 / 删除
fresh.store.upsertLlmEntry({ id: "custom-1", label: "公司网关",
  base_url: "https://gw.corp.com/v1", model: "qwen-plus", key: "sk-corp", custom: true });
ok(fresh.store.llmEntries().length === 2, "可同时保存多家供应商：" + fresh.store.llmEntries().length);
fresh.store.setActiveLlm("custom-1");
ok(fresh.store.activeLlmEntry().id === "custom-1", "可切换当前使用的供应商");
fresh.store.removeLlmEntry("custom-1");
ok(fresh.store.llmEntries().length === 1 && fresh.store.llm().activeId === "deepseek",
   "删除当前条目后自动回退到剩余条目");

// 无原生密钥库时，勾选仍只在当前进程使用密钥。
fresh.store.setLlmRemember(true);
fresh.store.upsertLlmEntry({ id: "deepseek", key: "sk-remembered" });
ok(!String(mem.get(LS_LLM)).includes("sk-remembered"), "无密钥库时即使勾选也不明文落盘");
ok(fresh.store.llmKey("deepseek") === "sk-remembered", "当前会话内仍可使用密钥");
const fresh2 = await import(STORE_URL + "?fresh=2");
ok(fresh2.store.activeLlmEntry().id === "deepseek", "当前供应商可跨会话恢复");
ok(fresh2.store.llmKey("deepseek") === "", "无密钥库时重载不恢复明文密钥");
ok(fresh2.store.llm().rememberKey === true, "记住标记被保留");

// 旧结构迁移：不能因为改结构就把用户已填的配置丢掉
mem.set(LS_LLM, JSON.stringify({ provider: "siliconflow", model: "old-model",
  base_url: "https://api.siliconflow.cn/v1", rememberKey: true, keys: { siliconflow: "sk-old" } }));
const fresh3 = await import(STORE_URL + "?fresh=3");
ok(fresh3.store.llmEntries().length === 1, "旧结构可迁移为条目列表");
ok(fresh3.store.llmKey("siliconflow") === "sk-old", "迁移后 Key 保留");
ok(!mem.get(LS_LLM).includes("sk-old"), "浏览器读取旧明文后清理历史副本，仅保留本次页面的 Key");
ok(fresh3.store.activeLlmEntry().model === "old-model", "迁移后模型保留");

// 清空
fresh3.store.clearLlm();
ok(!mem.has(LS_LLM) && fresh3.store.llmEntries().length === 0, "clearLlm 清空全部条目与 Key");

// ---------- 主题：默认跟随系统 + 清掉老版本自动写入的偏好 ----------
// 这个实例是从"带着 railfan_theme=dark 的旧状态"载入的（见文件开头预置的那一条）。
ok(store.theme() === "dark", "迁移只发生在 initTheme()，读偏好本身不擅自动它");
store.initTheme();
ok(store.theme() === "auto", "initTheme() 清掉老版本自动写入的 dark → 跟随系统");
ok(!mem.has("railfan_theme") || mem.get("railfan_theme") === "auto",
   "迁移后的偏好是 auto（不是残留的 dark）");
ok(mem.get("railfan_theme_v2") === "1", "落下迁移标记，避免每次都清");
store.setTheme("dark");
ok(store.theme() === "dark", "用户显式选过之后就按用户的选择来");
store.initTheme();
ok(store.theme() === "dark", "再启动一次不会把用户显式选的 dark 又清掉（迁移只跑一次）");
store.setTheme("auto");
ok(store.theme() === "auto", "用户也能主动选回「跟随系统」");

// 配额失败与普通错误不能误删尚未持久化的对话。
const browser = (await import(STORE_URL + "?quota=1")).store.load();
const selected = browser.sort().at(-1);
browser.setCurrent(selected.id);
selected.updatedAt = 1;
const beforeCount = browser.conversations.length;
const setter = localStorage.setItem;
try {
  localStorage.setItem = () => { throw new Error("普通浏览器存储错误"); };
  ok(browser.save() === "failed" && browser.conversations.length === beforeCount, "普通错误不触发历史裁剪");
  const quota = () => { throw Object.assign(new Error("容量不足"), { name: "QuotaExceededError" }); };
  localStorage.setItem = quota;
  ok(browser.save() === "failed" && browser.conversations.length === beforeCount, "配额重试失败后保留内存中的完整历史");
  localStorage.setItem = (...args) => { localStorage.setItem = setter; quota(); };
  ok(browser.save() === "trimmed" && browser.get(selected.id) && browser.currentId === selected.id &&
     browser.conversations.length === Math.floor(beforeCount * 0.8), "配额裁剪时保留较早的当前对话");
} finally { localStorage.setItem = setter; }

// 与原生桥共用的发送入口须在纯浏览器下保证失败回滚、重试定位和 token 统计。
const turnId = browser.create().id;
const firstTurn = await browser.beginTurn(turnId, { text: "北京到天津" });
ok(firstTurn.status === "ok" && browser.current().messages.length === 2 &&
   browser.current().messages[1].meta.streaming, "浏览器一次写入提问和占位回复");
ok(browser.updateMessage(turnId, 1, { replyId: firstTurn.replyId, content: "城际", meta: { usage: { total_tokens: 11 } } }) === "ok" &&
   browser.totalTokens() === 11, "浏览器回答按正确 ID 落盘并更新用量");
const priorMessages = browser.current().messages;
try {
  localStorage.setItem = () => { throw new Error("存储失败"); };
  const failed = await browser.beginTurn(turnId, { text: "更换目的地", replaceIndex: 0, expected: priorMessages });
  ok(failed.status === "failed" && browser.current().messages === priorMessages && browser.totalTokens() === 11,
     "编辑保存失败时保留原问题、回答与用量");
} finally { localStorage.setItem = setter; }
const secondTurn = await browser.beginTurn(turnId, { replaceIndex: 0, expected: priorMessages });
ok(secondTurn.status === "ok" && browser.totalTokens() === 0 &&
   browser.current().messages[0].id === priorMessages[0].id, "浏览器重生成保留提问和标识");
ok(browser.updateMessage(turnId, 1, { replyId: firstTurn.replyId, content: "迟到的第一条回答" }) === "changed" &&
   !browser.current().messages[1].content, "同一下标的新回复不会被旧流回写");
ok((await browser.beginTurn(turnId, { text: "旧编辑", replaceIndex: 0, expected: priorMessages })).status === "changed",
   "旧编辑不能截断开始编辑以后重生成的回答");
const edited = await browser.beginTurn(turnId, { text: "北京到唐山", replaceIndex: 0, expected: browser.current().messages });
ok(edited.status === "ok" && browser.current().messages[0].content === "北京到唐山" &&
   browser.current().messages.length === 2, "基于最新对话的编辑仍能正常发送");

const ROWS = "railfan_conversations_v1", CURRENT = "railfan_current_conv_v1";
function seedHistory(messages) {
  mem.clear();
  mem.set(ROWS, JSON.stringify([{ id: "local", messages }]));
  mem.set(CURRENT, "local");
}
const legacy = (id, content) => ({ role: "user", id, content });
const digest = text => createHash("sha256").update("local\n" + text, "utf8").digest("hex");
seedHistory([legacy("first", "同文 🚄"), legacy("second", "同文 🚄"), legacy("tail", "旧文")]);
const local = await import(STORE_URL + "?edits=legacy");
const history = local.store.load();
const split = await history.beginTurn("local", { replaceIndex: 1, expected: history.current().messages, text: "新偏好" });
const [drop] = local.pendingMemoryRetractions();
ok(split.status === "ok" && split.memorySourceId !== digest("同文 🚄") &&
   drop.source_ids.join() === digest("旧文"), "同会话旧消息重复时保留仍有支持的摘要，编辑内容另取标识");
ok(!JSON.stringify(drop).includes("旧文") && /^[0-9a-f-]{36}$/.test(drop.operation_id), "撤回待办只记录标识，操作使用 UUID");
const reloaded = await import(STORE_URL + "?edits=reloaded");
const resumed = reloaded.store.load();
ok(resumed.current().messages[1].meta.message_id === split.memorySourceId &&
   reloaded.pendingMemoryRetractions()[0].operation_id === drop.operation_id, "重新加载后恢复消息身份与待办操作");
reloaded.confirmMemoryRetraction(drop.operation_id);
const oldReplay = await resumed.beginTurn("local", { replaceIndex: 0, expected: resumed.current().messages });
ok(oldReplay.memorySourceId === digest("同文 🚄") && resumed.current().messages[0].id === "first" &&
   reloaded.pendingMemoryRetractions()[0].source_ids.join() === split.memorySourceId,
   "旧消息重生成回退到原文摘要，截断的新消息按独立标识撤回");
const lastOld = await resumed.beginTurn("local", { replaceIndex: 0, expected: resumed.current().messages, text: "最新版本" });
ok(lastOld.memorySourceId !== "first" && reloaded.pendingMemoryRetractions().some(op => op.source_ids.includes(digest("同文 🚄"))),
   "最后一个旧文来源被编辑后按 UTF-8 原文摘要撤回");
const duplicate = await resumed.beginTurn("local", { text: "最新版本" });
ok(duplicate.memorySourceId !== lastOld.memorySourceId, "新版同文问题保持独立身份");
const again = await resumed.beginTurn("local", { replaceIndex: 2, expected: resumed.current().messages, text: "改写版本" });
ok(again.memorySourceId === duplicate.memorySourceId &&
   reloaded.pendingMemoryRetractions().some(op => op.source_ids.includes(duplicate.memorySourceId)), "新版编辑复用来源并先登记旧版本撤回");

seedHistory(Array.from({ length: 251 }, (_, i) => ({ ...legacy("msg-" + i, "内容"), meta: { message_id: "src-" + i } })));
const bulk = local.store.load();
const beforeBulk = mem.get(ROWS);
try {
  localStorage.setItem = (key, value) => { if (key === ROWS) throw new Error("写盘失败"); setter(key, value); };
  const failed = await bulk.beginTurn("local", { replaceIndex: 0, expected: bulk.current().messages, text: "替换" });
  ok(failed.status === "failed" && local.pendingMemoryRetractions().length === 0 &&
     mem.get(ROWS) === beforeBulk, "会话保存失败时撤销所有暂存的撤回批次");
} finally { localStorage.setItem = setter; }
await bulk.beginTurn("local", { replaceIndex: 0, expected: bulk.current().messages, text: "替换" });
const batches = local.pendingMemoryRetractions();
ok(batches.map(item => item.source_ids.length).join() === "120,120,11" &&
   new Set(batches.flatMap(item => item.source_ids)).size === 251, "长会话分批撤回，每批最多 120 个独立标识");
const retainedCount = batches.length;
for (let i = 0; i < 101; i++) bulk.create();
ok(bulk.conversations.length === 100 && local.pendingMemoryRetractions().length === retainedCount,
   "自动容量裁剪不触发整会话撤回");
const explicit = bulk.currentId;
bulk.remove(explicit);
ok(local.pendingMemoryRetractions().some(v => v.session_id === explicit && v.all_sources),
   "用户主动删除会话时保存整会话撤回请求");

console.log(`\n结果：${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);
