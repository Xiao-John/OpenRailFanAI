// RailFanAI · 本机数据层（对话 / 供应商选择 / 偏好）
// 设计原则：
//   1) 所有数据先落**本机**（见下方 db：浏览器里是 localStorage，Android 应用里是
//      原生侧的应用私有文件），**服务端无状态**（v1 会话不落库）；
//   2) 写入做容量保护：对话数、单对话消息数、元信息体积都有上限，避免存储爆掉；
//   3) 不存任何"账号凭据"（社区版没有账号体系）。
//      例外：用户自备的 LLM Key（BYOK）可**按用户显式勾选**存在本机 —— 它是
//      用户自己的 Key，只发往用户自己配置的后端，不经过任何第三方；
//      未勾选时只保留在内存里（刷新即失效），见 setLlm/llmKey。

import { native } from "./native.js";
import { applyTheme, normalizeMode, watchSystemTheme } from "./theme.js";

const LS_CONVS = "railfan_conversations_v1";
const LS_CURRENT = "railfan_current_conv_v1";
const RETRACTION_PREFIX = "railfan_memory_retraction_v1_";
// 旧版把"累计 token"存成一个不受对话约束的全局计数器。**已废弃**：
// 现在按当前对话的消息现算（见 totalTokens）。这个键名留着只为在迁移时**清掉它**
// —— 不清的话它永远躺在用户存储里，将来有人看到会以为还有谁在读它。
const LS_TOTAL_STALE = "railfan_total_tokens";
const LS_THEME = "railfan_theme";
// 主题偏好的一次性迁移标记（见 migrateTheme）
const LS_THEME_MIGRATED = "railfan_theme_v2";
const LS_LLM = "railfan_llm_v1";

const MAX_CONVS = 100;          // 最多保留的对话数（超出丢最旧的、非当前）
const MAX_MSGS = 300;           // 单对话最多消息数
const MAX_THINK = 4000;         // 单条思考内容上限（字符）
const MAX_LOGS = 60;            // 单条流程日志行数上限
const MAX_SOURCES = 20;         // 单条来源数上限

// ================= 本机持久化通道 =================
//
// 为什么要在 localStorage 之上再加一层：
//
// localStorage 是**按「源」隔离**的，而源 = scheme://host:port。Android 一体化版
// 的后端跑在 127.0.0.1 的随机端口上，端口一旦变化（上次那个被别的 App 占了就换），
// 整个应用在浏览器眼里就成了"另一个站点" —— 对话、供应商配置、记住的 Key 全部读不到，
// 用户看到的是"我的数据没了"。这不是理论：真机上 http://127.0.0.1:58213 存的东西
// 在 http://127.0.0.1:43657 下就是读不到。
//
// 所以接了原生桥时（Android 应用），状态写进应用私有目录里的一个文件，与端口无关；
// 桥不存在时（桌面浏览器、node 单测）行为与从前完全一致，仍是 localStorage。
//
// 为什么不干脆把状态挪到后端 API：那会把整套数据层染成异步（store.js 现在全同步，
// 有几十个调用点）。而 @JavascriptInterface 的返回值是同步的，所以"走原生文件"
// 既解决了问题，又一行都不用改调用方。

const LS_FALLBACK = typeof localStorage !== "undefined" ? localStorage : null;

const sameValue = (a, b) => a === b || JSON.stringify(a) === JSON.stringify(b);

function messageTokens(message) {
  const usage = message?.role === "assistant" && message.meta?.usage;
  if (!usage) return 0;
  const count = usage.total_tokens ?? (Number(usage.prompt_tokens) + Number(usage.completion_tokens));
  return Number.isSafeInteger(count) && count >= 0 ? count : 0;
}

function tokenSum(messages) {
  return messages.reduce((sum, message) => sum + messageTokens(message), 0);
}

// 与后端 sessions.snapshot 一致，先用顶层 id，再用原生端的 meta.message_id。
// 旧消息不回写合成 id。重复的无 id 旧消息按同内容的出现顺序一一匹配。
function indexMessages(messages) {
  const seen = new Map();
  return new Map(messages.map(message => {
    const id = message.id || message.meta?.message_id;
    const key = id ? "id:" + id : JSON.stringify([message.role, message.content, message.createdAt]);
    const index = (seen.get(key) || 0) + 1;
    seen.set(key, index);
    return [index + ":" + key, message];
  }));
}

function mergeMessages(base, local, saved) {
  if (sameValue(base, saved)) return local;
  const before = indexMessages(base), ours = indexMessages(local), disk = indexMessages(saved);
  const result = [];
  for (const [key, message] of disk) {
    // 同一消息双方同时编辑时保留先提交的版本。只截断这次编辑看过的旧消息。
    if (!before.has(key) || !sameValue(message, before.get(key))) result.push(message);
    else if (ours.has(key)) result.push(ours.get(key));
  }
  // 只追加本次新增的消息，迟到的流式更新不能复活已被原生端截断的消息。
  for (const [key, message] of ours) {
    if (!before.has(key) && !disk.has(key)) result.push(message);
  }
  return result.slice(-MAX_MSGS);
}

function mergeConversation(base, local, saved) {
  if (sameValue(base, local)) return saved;
  if (sameValue(base, saved)) return local;
  const result = { ...saved };
  const title = row => [row.title, row.titleAuto, row.titleGenerated];
  if (!sameValue(title(base), title(local)) &&
      (sameValue(title(base), title(saved)) || (!local.titleAuto && saved.titleAuto))) {
    result.title = local.title;
    result.titleAuto = local.titleAuto;
    result.titleGenerated = local.titleGenerated;
  }
  if (!sameValue(base.messages, local.messages)) {
    const messages = mergeMessages(base.messages || [], local.messages || [], saved.messages || []);
    if (!sameValue(messages, saved.messages)) {
      result.messages = messages;
      if (Number.isSafeInteger(saved.totalTokens)) {
        result.totalTokens = Math.max(0, saved.totalTokens - tokenSum(saved.messages || [])) + tokenSum(messages);
      }
    }
  }
  if (!sameValue(result, saved)) result.updatedAt = Math.max(saved.updatedAt || 0, local.updatedAt || 0);
  return result;
}

function sessionFields(state) {
  const rows = state[LS_CONVS];
  return { rows: Array.isArray(rows) ? JSON.stringify(rows) : rows || "", id: state[LS_CURRENT] || "" };
}

function indexConversations(raw) {
  const rows = Array.isArray(raw) ? raw : JSON.parse(raw || "[]");
  if (!Array.isArray(rows) || rows.some(row => !row?.id || (row.messages && !Array.isArray(row.messages)))) {
    throw new Error("本机对话格式异常");
  }
  const index = new Map(rows.map(row => [row.id, row]));
  if (index.size !== rows.length) throw new Error("本机对话标识重复");
  return index;
}

class TurnConflict extends Error {
  constructor(status, saved, selected) {
    super(status);
    this.saved = saved;
    this.selected = selected;
  }
}

// 编辑、重生成以看到的完整消息列表为准。流式回复仅绑定原提问与占位回复，
// 因而另一端可在该轮之后继续追加，也可独立修改标题或草稿。
function checkTurn(guard, before, disk, saved, localId) {
  const prior = before.get(guard.id)?.messages || [];
  const current = disk.get(guard.id);
  const messages = current?.messages || [];
  if (current) {
    if (!guard.replyId && sameValue(prior, messages)) return;
    if (guard.replyId) {
      const reply = m => m.role === "assistant" && m.id === guard.replyId;
      const i = prior.findIndex(reply), j = messages.findIndex(reply);
      if (i > 0 && j > 0 && prior[i - 1].role === "user" &&
          sameValue(prior[i - 1], messages[j - 1]) && sameValue(prior[i], messages[j])) return;
    }
  }
  throw new TurnConflict(current ? "changed" : "deleted", saved, disk.has(localId) ? localId : saved.id);
}

/** 三方合并仅在另一写入者修改了会话时发生。明确删除优先，新会话与其他会话独立保留。 */
function mergeSessionPatch(patch, base, local, saved, guard) {
  if (base.rows === saved.rows && base.id === saved.id) return patch;
  const before = indexConversations(base.rows), ours = indexConversations(local.rows);
  const disk = indexConversations(saved.rows);
  if (guard && !guard.deleting) checkTurn(guard, before, disk, saved, local.id);
  const rows = [...ours.values()].filter(row => !before.has(row.id) && !disk.has(row.id));
  for (const [id, row] of disk) {
    if (!before.has(id)) rows.push(row);
    else if (ours.has(id)) rows.push(mergeConversation(before.get(id), ours.get(id), row));
  }
  const next = { ...patch };
  if (LS_CONVS in patch) next[LS_CONVS] = JSON.stringify(rows);
  // 自动保存、重命名、旧会话删除都不应把另一端刚切换的会话跳回去。
  const available = new Set(rows.map(row => row.id));
  const selected = LS_CURRENT in patch && saved.id === base.id && available.has(local.id);
  const current = selected ? local.id : available.has(saved.id) ? saved.id
    : available.has(local.id) ? local.id : rows[0]?.id;
  if (current !== saved.id) next[LS_CURRENT] = current || null;
  else delete next[LS_CURRENT];
  return next;
}

function writeNativePatch(patch, base, local, guard) {
  const sessionsChanged = LS_CONVS in patch || LS_CURRENT in patch;
  if (sessionsChanged && native.conversationPatchAvailable) {
    // 正常写入只过桥一次。若读改写间隙中 Compose 已提交，重读后按 id 合并再试。
    let expected = base;
    for (let attempt = 0; attempt < 4; attempt++) {
      if (attempt > 0) expected = sessionFields(JSON.parse(native.readState() || "{}"));
      const merged = mergeSessionPatch(patch, base, local, expected, guard);
      const result = native.applyConversationPatch(JSON.stringify(merged), expected.rows, expected.id);
      if (result === "ok") return LS_CURRENT in merged ? merged[LS_CURRENT] || "" : expected.id;
      if (result !== "stale") break;
    }
    throw new Error("原生对话合并失败");
  }
  // 老包没有比较后原子提交接口。写前也按最新会话合并，兼容两代旧桥。
  const latest = sessionsChanged || !native.statePatchAvailable ? JSON.parse(native.readState() || "{}") : null;
  const merged = sessionsChanged ? mergeSessionPatch(patch, base, local, sessionFields(latest), guard) : patch;
  if (native.statePatchAvailable) {
    if (!native.applyStatePatch(JSON.stringify(merged))) throw new Error("原生状态合并失败");
  } else {
    for (const [key, value] of Object.entries(merged)) {
      if (value === null) delete latest[key]; else latest[key] = value;
    }
    if (!native.writeState(JSON.stringify(latest))) throw new Error("原生状态写入失败");
  }
  if (!sessionsChanged) return base.id;
  return LS_CURRENT in merged ? merged[LS_CURRENT] || "" : latest[LS_CURRENT] || "";
}

let importedLlm = null;

/** 原生文件后端：缓存读取，合并本次实际修改的键。 */
function nativeBackend() {
  let doc = {};
  try {
    const raw = native.readState();
    doc = raw ? (JSON.parse(raw) || {}) : {};
  } catch (e) {
    // 文件损坏时宁可丢一次，也不要让应用启动就崩
    console.warn("[store] 原生状态解析失败，从空状态开始");
    doc = {};
  }

  // 记录上次本界面提交的视图，保持流式回答正在使用的消息下标稳定。
  let base = sessionFields(doc);
  // 首次启用原生存储时，把当前源里已有的数据搬过来。
  // 这是**最后的机会**：旧版本的数据躺在某个固定端口的 localStorage 里，
  // 升级后想找回它就得靠运气，所以只要原生侧还是空的就搬一次。
  const changed = new Set();
  if (!Object.keys(doc).length && LS_FALLBACK) {
    for (const k of [LS_CONVS, LS_CURRENT, LS_THEME, LS_LLM]) {
      const v = LS_FALLBACK.getItem(k);
      if (v == null) continue;
      if (k === LS_LLM) {
        importedLlm = restoreProviders(safeParse(v, null));
        doc[k] = publicProviderSettings(importedLlm);
        // 旧浏览器明文可能仍在。先按偏好迁移至密钥库或会话内存，再清理历史副本。
        try { LS_FALLBACK.setItem(k, doc[k]); } catch { /* 只读浏览器存储 */ }
      } else doc[k] = v;
      changed.add(k);
    }
    LS_FALLBACK.removeItem(LS_TOTAL_STALE);      // 反正是死键，顺手清掉
  }

  let timer = null;
  const flush = () => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    if (!changed.size) return true;
    try {
      const patch = Object.fromEntries([...changed].map(k => [k, k in doc ? doc[k] : null]));
      const local = sessionFields(doc);
      const selected = writeNativePatch(patch, base, local);
      base = { rows: local.rows, id: selected };
      changed.clear();
      return true;
    } catch {
      console.warn("[store] 状态写盘失败，保留本次修改以便重试");
      return false;
    }
  };
  const touch = (key) => {
    changed.add(key);
    // 桥是同步调用、会阻塞 JS 线程，而一次问答会触发十几次 save()。
    // 所以做合并：250ms 内的多次写入只落一次盘；页面隐藏/卸载时立即补写（见文件末尾）。
    if (!timer) timer = setTimeout(flush, 250);
  };

  return {
    kind: "native",
    getItem: (k) => (k in doc ? doc[k] : null),
    setItem: (k, v) => {
      if (doc[k] === String(v) && !changed.has(k)) return;
      doc[k] = String(v);
      touch(k);
    },
    removeItem: (k) => {
      delete doc[k];
      touch(k);
    },
    flushNow: flush,
    saveTurn(rows, guard) {
      // 先提交已排队的设置和新建会话。当前轮提交失败时不能被下一次定时保存重放。
      if (!flush()) return "failed";
      const local = { rows, id: guard.selected ?? doc[LS_CURRENT] ?? "" };
      const patch = { [LS_CONVS]: rows, ...guard.retractions };
      if (guard.selected != null) patch[LS_CURRENT] = guard.selected;
      try {
        const id = writeNativePatch(patch, base, local, guard);
        base = { rows, id };
        Object.assign(doc, patch);
        return "ok";
      } catch (error) {
        if (!(error instanceof TurnConflict)) return "failed";
        base = error.saved;
        doc[LS_CONVS] = base.rows;
        doc[LS_CURRENT] = error.selected;
        return error.message;
      }
    },
    confirmRetraction(key) {
      // 一个操作一个键。其他窗口在 HTTP 请求期间新提交的任务也能保留。
      writeNativePatch({ [key]: null }, base);
      delete doc[key];
    },
    /** 供测试用：不经过合并直接落盘。 */
    raw: () => doc,
  };
}

/**
 * 一次性迁移：清掉老版本**自动写入**的主题偏好（v0.1.5 起默认跟随系统）。
 *
 * 为什么非做不可：老代码每次启动都会执行 `setTheme(theme())`，而 `theme()` 在没存过偏好时
 * 返回 "dark" —— 于是每个用过旧版的设备都被记下了一个**用户从没选过**的 dark；
 * 而旧版界面上**根本没有**主题入口（`data-theme` 只能靠手改 localStorage 才动得了）。
 * 不迁移的话，"跟随系统"对老用户永远不生效，且表现为"新装的人是浅色、升级的人还是黑的"
 * 这种从现象上根本解释不通的差异。
 *
 * 只跑一次（标记位），且只删偏好本身 —— 用户在新界面里重新选一次就会重新落盘。
 * 返回是否真的迁移过（供测试断言，也可用于埋点）。
 */
function migrateTheme(backend) {
  if (backend.getItem(LS_THEME_MIGRATED) != null) return false;
  backend.setItem(LS_THEME_MIGRATED, "1");
  const stale = backend.getItem(LS_THEME);
  if (stale != null) backend.removeItem(LS_THEME);
  return stale != null;
}

function createBackend() {
  if (native.available) {
    try {
      return nativeBackend();
    } catch (e) {
      console.warn("[store] 原生存储不可用，退回 localStorage", e);
    }
  }
  return {
    kind: "localStorage",
    getItem: (k) => (LS_FALLBACK ? LS_FALLBACK.getItem(k) : null),
    setItem: (k, v) => {
      if (LS_FALLBACK) LS_FALLBACK.setItem(k, v);
    },
    removeItem: (k) => {
      if (LS_FALLBACK) LS_FALLBACK.removeItem(k);
    },
    flushNow() {},
  };
}

const db = createBackend();

// 切到后台/关页面时把合并中的写入补上 —— 否则最后 250ms 内的消息会丢。
// visibilitychange 是关键的那条：Android 应用被系统回收前一定会先转后台。
if (typeof document !== "undefined") {
  window.addEventListener("pagehide", () => db.flushNow());
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") db.flushNow();
  });
}

function uid() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes);
  else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  return hex(bytes).replace(/^(.{8})(.{4})(.{4})(.{4})/, "$1-$2-$3-$4-");
}

function hex(bytes) {
  return Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
}

function retraction(sessionId, fields) {
  const operation_id = uid();
  return { [RETRACTION_PREFIX + operation_id]: JSON.stringify({ session_id: sessionId, ...fields, operation_id }) };
}

// 旧 Web 消息即使已有顶层 id，当时发送给后端的来源仍是 session + 换行 + 原文的摘要。
async function sourceId(sessionId, message) {
  const id = message.meta?.message_id;
  if (typeof id === "string" && id.trim()) return id;
  const bytes = new TextEncoder().encode(sessionId + "\n" + message.content);
  return hex(new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256", bytes)));
}

async function replacedSources(sessionId, messages, index, text) {
  const sources = await Promise.all(messages.map(m => m.role === "user" ? sourceId(sessionId, m) : null));
  const retained = new Set(sources.slice(0, index));
  const original = sources[index];
  const unchanged = text == null || text === messages[index].content;
  // 旧版同文消息共享一个来源。若还有同来源的证据，编辑后的问题须另取标识。
  const source = unchanged || (!retained.has(original) && messages[index].meta?.message_id) ? original : uid();
  if (unchanged) retained.add(original);
  const removed = [...new Set(sources.slice(index).filter(id => id && !retained.has(id)))];
  const retractions = {};
  for (let i = 0; i < removed.length; i += 120) {
    Object.assign(retractions, retraction(sessionId, { source_ids: removed.slice(i, i + 120) }));
  }
  return { source, retractions };
}

/** 直接读取共享队列，包含原生端在页面打开后新增、确认的任务。 */
export function pendingMemoryRetractions() {
  const entries = db.kind === "native" ? Object.entries(JSON.parse(native.readState() || "{}"))
    : Array.from({ length: LS_FALLBACK?.length || 0 }, (_, i) => LS_FALLBACK.key(i))
      .filter(key => key?.startsWith(RETRACTION_PREFIX)).map(key => [key, LS_FALLBACK.getItem(key)]);
  return entries.filter(([key]) => key.startsWith(RETRACTION_PREFIX)).map(([key, value]) => {
    const body = JSON.parse(value);
    const valid = id => typeof id === "string" && id.trim() && id.length <= 128;
    if (!body || !valid(body.operation_id) || key !== RETRACTION_PREFIX + body.operation_id ||
        !valid(body.session_id) || !(body.all_sources === true || (Array.isArray(body.source_ids) &&
          body.source_ids.length > 0 && body.source_ids.length <= 120 && body.source_ids.every(valid)))) {
      throw new Error("待撤回的记忆来源格式异常");
    }
    const fields = body.all_sources === true ? { all_sources: true } : { source_ids: body.source_ids };
    return { operation_id: body.operation_id, session_id: body.session_id, ...fields };
  });
}

export function confirmMemoryRetraction(operationId) {
  const key = RETRACTION_PREFIX + operationId;
  if (db.kind === "native") db.confirmRetraction(key);
  else db.removeItem(key);
}

function safeParse(raw, fallback) {
  try {
    const v = JSON.parse(raw);
    return v == null ? fallback : v;
  } catch {
    return fallback;
  }
}

/**
 * 把旧的「单个选择 + key 表」结构迁移成「条目列表」。
 *
 * 为什么要写迁移而不是直接丢弃：老用户本机已经存了供应商选择与（可能记住的）Key，
 * 升级后不该让他们重填一遍 —— 掉配置比多几十行代码更伤。
 */
function _migrateLlm(raw) {
  if (!raw || typeof raw !== "object") return { entries: [], activeId: "", rememberKey: false };
  if (Array.isArray(raw.entries)) return raw;                 // 已是新结构
  const entries = [];
  const keys = raw.keys || {};
  const id = raw.provider === "custom" ? "custom" : (raw.provider || "default");
  if (raw.provider || raw.base_url) {
    entries.push({
      id,
      label: id === "custom" ? "自定义" : id,
      base_url: raw.base_url || "",
      model: raw.model || "",
      api: raw.api || "",
      key: keys[id] || keys[raw.provider] || "",
      custom: id === "custom",
    });
  }
  return { entries, activeId: entries.length ? id : "", rememberKey: !!raw.rememberKey };
}

// Main 可以为每个供应商单独选择是否记住 Key。普通切换和编辑不得重置其他供应商的选择。
function remembersKey(settings, entry) {
  return (entry.remember_key ?? settings.rememberKey) === true;
}

function restoreProviders(raw) {
  const settings = _migrateLlm(raw);
  if (native.secure.available) {
    for (const entry of settings.entries) {
      if (!remembersKey(settings, entry)) continue;
      const saved = native.secure.get(entry.id);
      if (saved) entry.key = saved;
      else if (entry.key) native.secure.put(entry.id, entry.key);
    }
  }
  return settings;
}

function publicProviderSettings(settings) {
  const withoutSecrets = ({ key, keys, api_key, apiKey, ...rest }) => rest;
  return JSON.stringify({
    ...withoutSecrets(settings),
    entries: settings.entries.map(entry => ({ ...withoutSecrets(entry), key: "" })),
  });
}

/** 压缩要持久化的 meta（思考/日志/来源都可能很长）。 */
function slimMeta(meta) {
  if (!meta || typeof meta !== "object") return {};
  const out = { ...meta };
  if (typeof out.thinking === "string" && out.thinking.length > MAX_THINK) {
    out.thinking = out.thinking.slice(0, MAX_THINK) + "…";
  }
  if (Array.isArray(out.processLogs) && out.processLogs.length > MAX_LOGS) {
    out.processLogs = out.processLogs.slice(-MAX_LOGS);
  }
  if (Array.isArray(out.sources) && out.sources.length > MAX_SOURCES) {
    out.sources = out.sources.slice(0, MAX_SOURCES);
  }
  return out;
}

function slimMessages(messages) {
  if (!Array.isArray(messages)) return [];
  // 原生会话含消息标识、记忆来源、附件引用和结构化结果；载入时完整保留。
  if (db.kind === "native") return messages;
  const list = messages.slice(-MAX_MSGS);
  return list.map((m) => ({
    id: m.id,
    createdAt: m.createdAt,
    role: m.role,
    content: String(m.content || ""),
    meta: m.role === "assistant" ? slimMeta(m.meta)
      : m.meta?.message_id ? { message_id: m.meta.message_id } : undefined,
  }));
}

// 聊天渲染会在消息对象上暂存 DOM 引用，序列化这些对象会产生循环引用或大量空对象。
function serializeConversations(rows) {
  return JSON.stringify(rows, (key, value) => key === "_refs" ? undefined : value);
}

function replaceUsage(conversation, before, after) {
  if (Number.isSafeInteger(conversation.totalTokens)) {
    conversation.totalTokens = Math.max(0, conversation.totalTokens - before) + after;
  }
}

function appendMessage(c, msg) {
  const item = { id: msg.source || uid(), createdAt: Date.now(), role: msg.role, content: String(msg.content || "") };
  if (msg.role === "assistant") item.meta = slimMeta(msg.meta);
  if (msg.role === "user") item.meta = { message_id: item.id };
  replaceUsage(c, 0, messageTokens(item));
  c.messages.push(item);
  if (c.messages.length > MAX_MSGS) c.messages = c.messages.slice(-MAX_MSGS);
  c.updatedAt = Date.now();
  if (c.titleAuto && !c.titleGenerated) {
    const firstUser = c.messages.find((m) => m.role === "user");
    if (firstUser && String(firstUser.content || "").trim()) {
      const t = String(firstUser.content).replace(/\s+/g, " ").trim();
      c.title = t.length > 18 ? t.slice(0, 18) + "…" : t;
    }
  }
  return item;
}

function truncateMessages(c, length) {
  c.messages = c.messages.slice(0, Math.max(0, length));
  if (Number.isSafeInteger(c.totalTokens)) c.totalTokens = (c.titleTokens || 0) + tokenSum(c.messages);
  c.updatedAt = Date.now();
}

function commitTurn(previous, next, replyId, retractions) {
  const index = store.conversations.indexOf(previous);
  store.conversations[index] = next;
  const status = store.save({ id: next.id, replyId, retractions });
  if (status === "deleted" || status === "changed") store.load();
  else if (status === "failed") store.conversations[index] = previous;
  return status;
}

function newConversation() {
  const now = Date.now();
  return { id: uid(), title: "新对话", titleAuto: true, createdAt: now, updatedAt: now, messages: [] };
}

function deleteConversations(ids) {
  if (!ids.length) return "ok";
  const previous = store.conversations, previousId = store.currentId;
  const removed = new Set(ids);
  const retractions = {};
  for (const id of removed) Object.assign(retractions, retraction(id, { all_sources: true }));
  store.conversations = previous.filter(c => !removed.has(c.id));
  if (!store.conversations.length) store.conversations.push(newConversation());
  if (removed.has(previousId)) store.currentId = store.sort()[0].id;
  const selected = previousId !== store.currentId ? store.currentId : undefined;
  const status = store.save({ deleting: true, selected, retractions });
  if (status === "failed") {
    store.conversations = previous;
    store.currentId = previousId;
  }
  return status;
}

export const store = {
  conversations: [],
  currentId: null,

  // ---------- 载入 / 保存 ----------
  load() {
    this._conversationReadFailed = false;
    try {
      this.conversations = [...indexConversations(db.getItem(LS_CONVS)).values()];
    } catch {
      // 不用空会话覆盖无法完整读取的历史。
      this._conversationReadFailed = true;
      this.conversations = [];
    }
    this.conversations.forEach((c) => {
      c.messages = slimMessages(c.messages);
      if (db.kind === "native") return;
      if (!c.createdAt) c.createdAt = Date.now();
      if (!c.updatedAt) c.updatedAt = c.createdAt;
      if (!c.title) c.title = "新对话";
    });
    this.currentId = db.getItem(LS_CURRENT) || null;
    if (!this.conversations.length) {
      this.create();                       // 首次进入给一个空对话
    } else if (!this.conversations.some((c) => c.id === this.currentId)) {
      this.currentId = this.sort()[0].id;
    }
    return this;
  },

  save(guard) {
    if (this._conversationReadFailed) return "failed";
    // localStorage 没有多键事务。先登记撤回，再改会话，保存失败只撤销本次写入的键。
    const staged = [];
    let status = "failed";
    try {
      if (db.kind === "localStorage") for (const [key, value] of Object.entries(guard?.retractions || {})) {
        db.setItem(key, value);
        staged.push(key);
      }
      status = this._saveRows(guard);
      return status;
    } catch { return "failed"; }
    finally {
      if (status === "failed") for (const key of staged) {
        try { db.removeItem(key); } catch { /* 存储切换为只读 */ }
      }
    }
  },

  _saveRows(guard) {
    const newest = count => {
      const rows = this.sort().slice(0, Math.max(1, count));
      const current = this.get(this.currentId);
      if (current && !rows.includes(current)) rows[rows.length - 1] = current;
      return rows;
    };
    // 容量上限由各后端自行管理。WebView 打开原生长历史不能把第 101 条起当成用户删除。
    let rows = db.kind === "localStorage" && this.conversations.length > MAX_CONVS
      ? newest(MAX_CONVS) : this.conversations;
    let outcome = "ok";
    try {
      const serialized = serializeConversations(rows);
      if (guard && db.kind === "native") return db.saveTurn(serialized, guard);
      db.setItem(LS_CONVS, serialized);
    } catch (e) {
      if (db.kind !== "localStorage" || e?.name !== "QuotaExceededError") return "failed";
      // 浏览器配额超限时保留当前对话，成功落盘后才更新内存中的列表。
      rows = newest(Math.floor(rows.length * 0.8));
      try {
        db.setItem(LS_CONVS, serializeConversations(rows));
        outcome = "trimmed";
      } catch {
        return "failed";
      }
    }
    this.conversations = rows;
    try {
      // 提交一轮不会切换会话。避免消息已落盘、重复写选择项却失败后又回滚内存。
      if ((!guard || guard.selected) && this.currentId) db.setItem(LS_CURRENT, this.currentId);
    } catch {
      // 删除已落盘，旧选择项可在加载时恢复，不能回滚本轮的撤回记录。
      if (!guard?.deleting) return "failed";
    }
    return outcome;
  },

  // ---------- 查询 ----------
  sort() {
    return this.conversations.slice().sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
  },
  search(kw) {
    const q = String(kw || "").trim().toLowerCase();
    const list = this.sort();
    if (!q) return list;
    return list.filter((c) => {
      if ((c.title || "").toLowerCase().includes(q)) return true;
      return c.messages.some((m) => String(m.content || "").toLowerCase().includes(q));
    });
  },
  get(id) {
    return this.conversations.find((c) => c.id === id) || null;
  },
  current() {
    return this.get(this.currentId) || this.create();
  },

  // ---------- 变更 ----------
  create() {
    const conv = newConversation();
    this.conversations.unshift(conv);
    this.currentId = conv.id;
    this.save();
    return conv;
  },
  setCurrent(id) {
    if (!this.get(id)) return;
    this.currentId = id;
    this.save();
  },
  rename(id, title) {
    const c = this.get(id);
    if (!c) return;
    const t = String(title || "").trim();
    c.title = t || "新对话";
    c.titleAuto = !t;
    c.titleGenerated = false;
    c.updatedAt = Date.now();
    this.save();
  },
  remove(id) {
    return deleteConversations(this.get(id) ? [id] : []);
  },
  clearAll() {
    return deleteConversations(this.conversations.map(c => c.id));
  },

  /** 提问、编辑或重生成与占位回复一起提交。成功后才可清空输入、启动网络请求。 */
  async beginTurn(convId, { text, replaceIndex, expected, answer = "", meta = { streaming: true } }) {
    const c = this.get(convId);
    if (!c) return { status: "deleted" };
    let source, retractions;
    if (replaceIndex != null) {
      if (c.messages !== expected || c.messages[replaceIndex]?.role !== "user") {
        return { status: "changed" };
      }
      try {
        ({ source, retractions } = await replacedSources(convId, expected, replaceIndex, text));
      } catch { return { status: "failed" }; }
      if (this.get(convId) !== c || c.messages !== expected || this.currentId !== convId) return { status: "changed" };
    } else if (text == null) return { status: "changed" };
    const next = { ...c, messages: c.messages.slice() };
    if (replaceIndex != null) truncateMessages(next, replaceIndex + (text == null ? 1 : 0));
    if (text != null) source = appendMessage(next, { role: "user", content: text, source }).id;
    const reply = appendMessage(next, { role: "assistant", content: answer, meta });
    const status = commitTurn(c, next, undefined, retractions);
    return { status, replyId: reply.id, memorySourceId: source };
  },

  /** 添加消息；助手消息的 meta 会被压缩后持久化。 */
  addMessage(convId, msg) {
    const c = this.get(convId);
    if (!c) return null;
    const item = appendMessage(c, msg);
    this.save();
    return item;
  },

  /** 截断当前对话的消息（编辑重发 / 重新生成用）。 */
  truncate(convId, length) {
    const c = this.get(convId);
    if (!c) return;
    truncateMessages(c, length);
    this.save();
  },

  updateAssistantMeta(convId, index, meta) {
    const c = this.get(convId);
    if (!c || !c.messages[index]) return;
    const previous = messageTokens(c.messages[index]);
    c.messages[index].meta = slimMeta(meta);
    replaceUsage(c, previous, messageTokens(c.messages[index]));
    c.updatedAt = Date.now();
    this.save();
  },

  /** 流式结束后把内存中的正文与 meta 写回存储（流式过程中不逐字写，避免频繁 JSON 序列化）。 */
  updateMessage(convId, index, { content, meta, replyId } = {}) {
    const c = this.get(convId);
    if (!c) return "deleted";
    const prior = c.messages[index];
    if (!prior || (replyId && (prior.id !== replyId || prior.role !== "assistant" ||
        c.messages[index - 1]?.role !== "user"))) return "changed";
    const next = { ...c, messages: c.messages.slice(), updatedAt: Date.now() };
    const m = { ...prior };
    next.messages[index] = m;
    if (content != null) m.content = String(content);
    if (meta != null && m.role === "assistant") {
      const previous = messageTokens(m);
      m.meta = slimMeta(meta);
      replaceUsage(next, previous, messageTokens(m));
    }
    if (replyId) return commitTurn(c, next, replyId);
    Object.assign(c, next);
    return this.save();
  },

  stats() {
    let msgs = 0;
    for (const c of this.conversations) msgs += c.messages.length;
    return { convs: this.conversations.length, msgs };
  },

  // ---------- 累计 token ----------
  //
  // **按"当前对话"求和，不再是一个全局计数器。**
  //
  // 旧实现把用量累加进一个 localStorage 全局值（`railfan_total_tokens`），于是：
  //   · 新开一个对话，底部那个数**不归零**（它是历史总和，不是这次的）；
  //   · 删消息 / 编辑重发之后，数字**只增不减** —— 它记的是"发生过什么"，
  //     而用户读它是在问"我现在这段对话花了多少"。
  // 从消息里现算就把这两个问题一起消掉了，并且**自愈**：删了、改了，数字自然跟着变。
  //
  // 配套改动（缺一不可）：后端流式请求必须显式索取 usage
  // （`stream_options.include_usage`，见 backend/app/llm/client.py）。否则每条
  // 消息的 usage 都是 0，求和的结果恒为 0 —— 那只是把"数字不对"换成了"数字没有"。
  totalTokens() {
    const conv = this.current();
    return Number.isSafeInteger(conv.totalTokens) ? conv.totalTokens : tokenSum(conv.messages);
  },

  // ---------- 外观主题 ----------
  //
  // 三个模式：auto（跟随系统，**默认**）/ light / dark。
  // 默认从"dark"改成"auto"：社区版面向的是普通用户，系统是浅色却给人一个黑界面
  // 属于"我的应用坏了"级别的观感；显式选过 light/dark 的用户不受影响。
  theme() {
    return normalizeMode(db.getItem(LS_THEME));
  },
  setTheme(mode) {
    const m = normalizeMode(mode);
    db.setItem(LS_THEME, m);
    return applyTheme(m);
  },
  /**
   * 启动时应用主题，并在系统切换深浅色时实时跟随（不刷新页面）。
   *
   * 系统一变就无条件重算：显式 light/dark 模式下 `applyTheme` 的结果与系统无关，
   * 所以不需要在这里判断"是不是 auto"——少一个分支就少一处装错监听器的机会。
   */
  initTheme() {
    migrateTheme(db);
    const applied = this.setTheme(this.theme());
    if (this._themeUnwatch) this._themeUnwatch();      // 防重复挂载（真机上监听器不会自己回收）
    this._themeUnwatch = watchSystemTheme(() => applyTheme(this.theme()));
    return applied;
  },

  // ---------- LLM 供应商（BYOK）----------
  // 结构（v2，条目列表模型）：
  //   {
  //     entries: [ { id, label, base_url, model, api, key, custom } ],
  //     activeId: "deepseek",        // 当前使用哪一条
  //     rememberKey: false           // 是否把 Key 落盘
  //   }
  // - 除 key 外的字段不是秘密，始终持久化；
  // - key 只在用户勾选"记住 Key"时落盘，否则仅留在内存（本对象）里。
  //
  // 为什么从"单个选择"改成"条目列表"：旧结构只能表达"当前用哪家 + 一张 key 表"，
  // 于是界面上"选择供应商"和"填写自定义地址"必然被拆成两套互不相干的表单，
  // 用户得先自我归类。列条模型让两者变成同一种东西，界面才能是一张列表 + 一个表单。
  llm() {
    if (!this._llm) {
      const raw = safeParse(db.getItem(LS_LLM), null);
      const legacyKeys = raw?.keys || raw?.key || raw?.entries?.some?.(e => e?.key || e?.api_key || e?.apiKey);
      this._llm = importedLlm || restoreProviders(raw);
      importedLlm = null;
      if (legacyKeys) {
        try { db.setItem(LS_LLM, publicProviderSettings(this._llm)); } catch { /* 只读存储 */ }
      }
    }
    return this._llm;
  },
  _persistLlm(changedEntries = []) {
    const next = this.llm();
    if (native.secure.available) {
      for (const entry of changedEntries) {
        if (remembersKey(next, entry)) native.secure.put(entry.id, entry.key || "");
        else native.secure.remove(entry.id);
      }
    }
    try {
      db.setItem(LS_LLM, publicProviderSettings(next));
    } catch {
      /* 容量满等情况：退化为仅内存，不阻断使用 */
    }
    return next;
  },
  setLlmRemember(rememberKey) {
    const settings = this.llm();
    settings.rememberKey = !!rememberKey;
    for (const entry of settings.entries) {
      if ("remember_key" in entry) entry.remember_key = settings.rememberKey;
    }
    return this._persistLlm(settings.entries);
  },
  llmEntries() {
    return this.llm().entries || [];
  },
  llmEntry(id) {
    return this.llmEntries().find((e) => e.id === id) || null;
  },
  activeLlmEntry() {
    const s = this.llm();
    return this.llmEntry(s.activeId) || this.llmEntries()[0] || null;
  },
  /** 新增或更新一条供应商条目（按 id 覆盖）。 */
  upsertLlmEntry(entry) {
    const s = this.llm();
    const entries = s.entries || [];
    const i = entries.findIndex((e) => e.id === entry.id);
    if (i >= 0) entries[i] = { ...entries[i], ...entry };
    else entries.push(entry);
    if (!s.activeId) s.activeId = entry.id;      // 第一条自动成为当前使用
    return this._persistLlm([this.llmEntry(entry.id)]);
  },
  removeLlmEntry(id) {
    const s = this.llm();
    s.entries = (s.entries || []).filter((e) => e.id !== id);
    if (s.activeId === id) s.activeId = s.entries[0] ? s.entries[0].id : "";
    native.secure.remove(id);          // 条目删了，密钥库里的 Key 不能留
    return this._persistLlm();
  },
  setActiveLlm(id) {
    this.llm().activeId = id;
    return this._persistLlm();
  },
  /** 保持旧 API 可用（少数调用点仍按 id 取 Key）。 */
  llmKey(id) {
    const e = this.llmEntry(id);
    return (e && e.key) || "";
  },
  setLlmKey(id, key) {
    const e = this.llmEntry(id);
    if (e) this.upsertLlmEntry({ id, key });
    return this.llm();
  },
  clearLlm() {
    // 密钥库里的副本也要清 —— 否则"清空"只清了引用，Key 还躺在系统里。
    if (native.secure.available) {
      for (const e of this.llmEntries()) native.secure.remove(e.id);
    }
    importedLlm = null;
    this._llm = { entries: [], activeId: "", rememberKey: false };
    db.removeItem(LS_LLM);
  },

};

export { uid };

// 供测试与诊断使用：当前生效的持久化后端（"native" = Android 应用私有文件，
// "localStorage" = 浏览器）。把它暴露出来，"数据到底存在哪"就不用靠猜。
export const persistence = db;
