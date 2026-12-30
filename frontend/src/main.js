// RailFanAI —— 前端入口（多对话 + 设置 + 移动优先自适应）
// 版本号不写在这里：唯一来源是仓库根的 VERSION，由 pages.loadAppVersion() 运行时取。
//
// 结构：
//   store.js   本机数据层（对话与偏好，localStorage）
//   pages.js   内容页（使用帮助、免责声明、关于）
//   main.js    应用外壳：路由（hash）、侧栏会话列表、对话视图（SSE 流式）
//
// 能力（延续 M8/M10，并新增多对话）：
//   1) 多对话：会话列表可新建/切换/重命名/删除/搜索，数据保存在本机浏览器，不再"新对话覆盖旧的"
//   2) 多轮上下文：以当前对话的消息为准，每次把此前消息作为 history 回传
//   3) 暂停输出：生成中「发送」变「■ 停止」，AbortController 中断并保留已生成内容
//   4) 编辑重发 / 重新生成：丢弃目标消息之后的内容后重跑
//   5) 三端自适应：移动优先（抽屉侧栏），≥1024px 侧栏常驻
//   6) 无需登录：对话匿名可用，不存任何凭据
import { renderComparison } from "./train-comparison.js";
import { safeHttpSource, routingSourceUrl } from "./source-links.js";
import { store, pendingMemoryRetractions, confirmMemoryRetraction } from "./store.js";
import { themeCommand, fileCommand, fileHistory, historyText, inputTypes, pickTextFile, downloadArtifact } from "./agent.js";
import { newsCommand, newsRefreshAction, newsText, renderRailNewsCard } from "./rail-news.js";
import { renderRailRouteCard } from "./rail-route.js";
import { renderDataExportCard } from "./data-export.js";
const agentFiles = new Map();
let previousAgentTheme = null;
import { renderMarkdown } from "./markdown.js";
import { rafThrottle } from "./throttle.js";
import { native } from "./native.js";
import {
  normalizeDisplayResults,
  extractTrainMeta,
  tierBadgeTone,
  mergeDisplayCard,
  normalizeStationScreen,
  normalizeRailLogSummary,
  normalizeRailLogDraft,
  normalizeSpottingWindow,
  normalizeTransferPlan,
} from "./display-result.js";
import { UI_COPY } from "./ui-copy.js";
import { renderDocPage, renderSettingsPage, versionLabel, loadAppVersion,
         ROOT_KEY_ID } from "./pages.js";

// API 地址：默认与页面同源（空串 → 相对路径）；可由宿主注入 window.__API_BASE__
const API_BASE = window.__API_BASE__ || "";

// 由后端按 operation_id 幂等处理，启动、删除和下一次发送共用同一批未完成请求。
const retractionsInFlight = new Map();
const RETRACTION_ERROR = "旧记忆尚未撤回，请检查本机服务后重试。";
const RETRACTION_AUTH = "旧记忆撤回需要本机服务授权，请重新打开应用后重试。";

async function memoryJson(path, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 4000);
  try {
    const response = await fetch(API_BASE + "/api/memory/v2/" + path, { ...options, signal: controller.signal });
    if (!response.ok) throw new Error([401, 403].includes(response.status) ? RETRACTION_AUTH : RETRACTION_ERROR);
    return await response.json();
  } finally { clearTimeout(timer); }
}

async function sendRetraction(operation) {
  const result = await memoryJson("sources/retract", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(operation),
  });
  if (!["retracted", "unchanged"].includes(result?.status)) throw new Error(RETRACTION_ERROR);
  confirmMemoryRetraction(operation.operation_id);
}

// 没有待办时不创建请求。每次只确认已经成功的一项，失败时保留原操作标识。
function retryMemoryRetractions() {
  let pending;
  try { pending = pendingMemoryRetractions(); } catch { return Promise.resolve(RETRACTION_ERROR); }
  if (!pending.length) return null;
  return (async () => {
    for (const operation of pending) {
      const id = operation.operation_id;
      if (!retractionsInFlight.has(id)) {
        retractionsInFlight.set(id, sendRetraction(operation).finally(() => retractionsInFlight.delete(id)));
      }
      await retractionsInFlight.get(id);
    }
    return "";
  })().catch(error => error?.message === RETRACTION_AUTH ? RETRACTION_AUTH : RETRACTION_ERROR);
}

function retryMemoryInBackground() {
  retryMemoryRetractions()?.then(error => { if (error) toast(error, 4000); });
}

async function memoryModeForTurn() {
  const sync = retryMemoryRetractions();
  let settings;
  try { settings = await memoryJson("settings"); } catch { /* 未连接本机服务时仍可使用普通对话 */ }
  if (sync && settings?.enabled && settings.advanced_enabled) {
    const error = await sync;
    if (error) throw new Error(error);
  } else if (sync) {
    // 普通模式不等待后台清理，待撤回的偏好也不能进入本次上下文。
    sync.then(error => { if (error) toast(error, 4000); });
    return "off";
  }
  return settings?.enabled === true ? "local" : "off";
}

// ---------- DOM ----------
const chatEl = document.getElementById("chat");
const inputEl = document.getElementById("input");
const sendBtn = document.getElementById("send");
const totalEl = document.getElementById("total-tokens");
const ctxEl = document.getElementById("ctxinfo");
const toastEl = document.getElementById("toast");
const sidebarEl = document.getElementById("sidebar");
const scrimEl = document.getElementById("scrim");
const convListEl = document.getElementById("conv-list");
const convSearchEl = document.getElementById("conv-search");
const menuBtn = document.getElementById("menu-btn");
const historyBtn = document.getElementById("history-btn");
const newChatTopBtn = document.getElementById("new-chat-top");
const convTitleEl = document.getElementById("conv-title");
const viewChat = document.getElementById("view-chat");
const viewPage = document.getElementById("view-page");
const pageBody = document.getElementById("page-body");
const verBadge = document.getElementById("ver-badge");
const llmBtn = document.getElementById("llm-btn");

// ---------- 运行态 ----------
const state = {
  generating: false,
  controller: null,
  convId: null,       // 当前对话 id（与 store.currentId 同步）
  live: null,         // {convId, index}：此刻正在流式生成的那条消息（见 renderAssistantRow）
  providers: [],      // 服务端返回的供应商列表（用于顶栏显示名字）
  serverCapabilities: [], // 服务端 /api/sessions 声明支持的能力
  llmReady: false,
  apiKeyError: null,
  autoFollow: true,
  pendingBottom: false,
  readingAnchor: null,
};

// ---------- LLM 供应商（BYOK）----------
function activeCloudEntry() {
  const entries = store.llmEntries().filter((e) => !["ondevice", "ollama", "lmstudio", "vllm"].includes(e.id));
  return entries.find((e) => e.id === store.llm().activeId) || entries[0] || null;
}

/** 组装随请求下发的供应商覆盖；未做任何选择时返回空对象（用服务端配置）。 */
function llmSpec() {
  const e = activeCloudEntry();
  if (!e) return {};                       // 一条都没配 → 用服务端配置
  const spec = {};
  if (e.custom || !e.id || e.id.startsWith("custom-")) {
    if (e.base_url) spec.base_url = e.base_url;   // 自定义：按地址下发
  } else {
    spec.provider = e.id;                        // 预设：按 id 下发
    if (e.base_url) spec.base_url = e.base_url;   // 允许覆盖地址（中转站场景）
  }
  if (e.model) spec.model = e.model;
  if (e.api) spec.api = e.api;
  if (e.key) spec.api_key = e.key;
  if (e.max_tokens) spec.max_tokens = e.max_tokens;
  if (e.context_tokens) spec.context_tokens = e.context_tokens;
  return spec;
}

/**
 * 判断"当前是否已配置可用模型"。
 *
 * **必须先看客户端自己的 BYOK 条目**，再看服务端 llm_ready：
 * Android 等自备 Key 的场景下服务端根本没有 Key（返回 llm_ready=false），
 * 若只看服务端，用户明明配好了却会被判定为"未配置"而拦下发送（实测踩到）。
 */
function llmConfigured() {
  const e = activeCloudEntry();
  if (e) {
    if (e.key) return true;
  }
  return !!state.llmReady || !!state.llmMock;
}

/**
 * 顶栏入口：显示"⚙️ 设置"，并把当前实际生效的供应商接在后面。
 *
 * 为什么还留这一截后缀：这个按钮同时是"现在到底在用谁"的唯一提示（BYOK 场景下
 * 用户经常以为在跑 A 其实在跑 B）。按钮名字必须叫「设置」（它现在同时承载模型配置
 * 与关于），但把供应商整段丢掉是拿功能换整洁，所以折中成「设置 · <名字>」——
 * 后缀截断到 16 字，否则长模型名会把标题和对话名挤没。
 */
async function refreshProviderBadge() {
  if (!llmBtn) return;
  const e = activeCloudEntry();
  // 没有可用供应商时沿用旧文案"未配置"：这是它变成纯「设置」入口后
  // 唯一还留在顶栏的配置状态提示（引导条被用户关掉时全靠它）
  let text = "未配置";
  let title = "尚未配置模型 —— 点击选择供应商并填入 API Key";
  if (e) {
    text = e.model || e.label || e.id;
    title = `当前使用：${e.label || e.id}${e.model ? " · " + e.model : ""}`
      + `${e.base_url ? "\n" + e.base_url : ""}`;
    if (!e.key) {
      text = "缺 Key";
      title += "\n（尚未填写 API Key）";
    }
  } else {
    const p = state.providers.find((x) => x.id === state.serverActive);
    if (p) { text = p.label; title = "使用服务端配置：" + p.label; }
  }
  const txtEl = llmBtn.querySelector(".txt");
  if (txtEl) {
    if (String(text).length > 16) text = String(text).slice(0, 16) + "…";
    txtEl.textContent = text ? " 设置 · " + text : " 设置";
  }
  llmBtn.title = title + "（点击修改）";
}

const SUPPORTED_WEB_CAPABILITIES = [
  "ticket_fare_availability_v1",
  "agent_v2",
  "rail_code_lookup_v1",
  "display_schema_v2",
  "station_screen_v2",
  "rail_news_v1",
  "rail_route_v2",
  "raillog_v1",
  "spotting_window_v1",
  "transfer_plan_v1",
  "train_comparison_v1",
  "memory_v2",
  "assistant_profile_v1",
  "assistant_personality_v1",
  "prompt_bundle_v1",
  "interaction_timing_v1",
];

function clientCapabilities() {
  if (!Array.isArray(state.serverCapabilities) || !state.serverCapabilities.length) return [];
  const serverSet = new Set(state.serverCapabilities);
  return SUPPORTED_WEB_CAPABILITIES.filter((cap) => serverSet.has(cap));
}

async function loadSessionCapabilities() {
  try {
    const resp = await fetch(API_BASE + "/api/sessions");
    if (!resp.ok) return;
    const body = await resp.json();
    if (Array.isArray(body.supported_client_capabilities)) {
      state.serverCapabilities = body.supported_client_capabilities;
    }
  } catch {
    /* 服务端不可达时保持默认空能力 */
  }
}

async function loadProviders() {
  try {
    const resp = await fetch(API_BASE + "/api/providers");
    if (!resp.ok) return;
    const body = await resp.json();
    state.providers = body.providers || [];
    state.serverActive = body.active || "";
    state.llmReady = !!body.llm_ready;
    state.llmMock = !!body.mock;
  } catch {
    /* 服务端不可达时保持空列表，顶栏退回"服务端默认" */
  }
  await refreshProviderBadge();
  renderLlmNotice();
  updateCtxInfo(null);   // 参数为空时自行取当前对话消息
}

/**
 * 未配置模型时给出**可操作的引导**（而不是等用户问完再报错）。
 *
 * 三种情形分开处理，因为用户该做的事完全不同：
 *   - Mock 模式：能用，但回答是确定性的本地 mock，需说明清楚，避免误以为是真模型；
 *   - 未配置任何 Key：引导去设置页填自己的 Key（社区版不内置 Key）；
 *   - 已配置：不打扰。
 */
function renderLlmNotice() {
  const box = document.getElementById("llm-notice");
  const text = document.getElementById("llm-notice-text");
  const go = document.getElementById("llm-notice-go");
  if (!box || !text) return;

  if (state.llmNoticeDismissed) {
    box.classList.add("hidden");
    return;
  }

  if (state.llmMock) {
    text.textContent = "当前为 Mock 演示模式（LLM_MOCK=true）：回答由本地确定性规则生成，不是真实模型。";
    go.textContent = "配置真实模型";
    box.classList.remove("hidden");
  } else if (!llmConfigured()) {
    text.textContent = "尚未配置模型 API：请在设置页添加云端服务提供方，填写自己的 API Key。";
    go.textContent = "去配置";
    box.classList.remove("hidden");
  } else {
    box.classList.add("hidden");
  }

  if (!go._wired) {
    go._wired = true;
    go.addEventListener("click", () => navigate("#/settings"));
    const close = document.getElementById("llm-notice-close");
    if (close) {
      close.addEventListener("click", () => {
        // 关闭是会话级记忆：不要每次重绘又弹回来
        state.llmNoticeDismissed = true;
        box.classList.add("hidden");
      });
    }
  }
}

// ---------- 小工具 ----------
// Markdown 渲染在 ./markdown.js 里：它的规则（尤其表格）边界情况多，
// 单独成模块才能用 node 直接跑测试，不必起浏览器。
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}
function details(title, bodyNodes) {
  const d = el("details", "fold");
  d.appendChild(el("summary", null, title));
  const div = el("div", "fold-body");
  for (const n of bodyNodes) div.appendChild(n);
  d.appendChild(div);
  return d;
}
let toastTimer = null;
/** duration 可调：默认 1.8s 够读"已复制"，但读不完一句要用户照做的长提示。 */
function toast(msg, duration = 1800) {
  if (!toastEl) return;
  toastEl.textContent = msg;
  toastEl.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove("show"), duration);
}
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("已复制");
  } catch {
    const ta = el("textarea", null, text);
    ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); toast("已复制"); }
    catch { toast("复制失败，请手动选择"); }
    document.body.removeChild(ta);
  }
}
/** 分享一条回答：正文与「复制」保持一致（避免"复制到的是 A、分享出去的是 B"），
 *  再附上来源链接 —— 收到的人想核对出处时不必回头找。 */
async function shareText(msg) {
  let text = newsText(msg);
  const sources = msg?.meta?.sources;
  const extra = Array.isArray(sources) ? sources.filter(url => !text.includes(url)) : [];
  if (extra.length) text += "\n\n数据来源：\n" + extra.join("\n");
  try {
    const ok = await native.share(text);
    // 返回值只表示"分享面板有没有被唤起"：用户在系统面板上按返回取消是正常操作，
    // 弹错误只会让人以为程序坏了。
    //
    // 但**桌面浏览器没有分享面板**时，native.share 会退化成"复制到剪贴板" ——
    // 那种情况下什么都不说，用户点了没反应，只会以为坏了。所以这一条要如实讲。
    if (!native.available && !navigator.share) {
      toast(ok ? "当前环境没有分享面板，内容已复制到剪贴板" : "复制失败：请改用「复制」按钮");
    }
  } catch (e) {
    toast("分享失败：" + ((e && e.message) || "当前环境不支持分享"));
  }
}

function rememberReadingAnchor() {
  if (state.autoFollow) return;
  const box = chatEl.getBoundingClientRect();
  const row = [...chatEl.children].find((node) => {
    const rect = node.getBoundingClientRect();
    return rect.height > 0 && rect.bottom > box.top && rect.top < box.bottom;
  });
  if (row) state.readingAnchor = { element: row, top: row.getBoundingClientRect().top };
}

function restoreReadingAnchor() {
  const anchor = state.readingAnchor;
  if (!anchor?.element?.isConnected || state.autoFollow) return;
  const delta = anchor.element.getBoundingClientRect().top - anchor.top;
  if (Math.abs(delta) > 0.1) chatEl.scrollTop += delta;
}

function scrollBottom(force = false) {
  if (!force && !state.autoFollow) {
    state.pendingBottom = true;
    const cue = document.getElementById("new-content-cue");
    if (cue) cue.hidden = false;
    requestAnimationFrame(restoreReadingAnchor);
    return;
  }
  chatEl.scrollTop = chatEl.scrollHeight;
  // WebView 在首帧排版后还可能调整字体和按钮高度；下一帧再对齐一次。
  requestAnimationFrame(() => { if (force || state.autoFollow) chatEl.scrollTop = chatEl.scrollHeight; });
}

function relTime(ts) {
  const d = Date.now() - (ts || 0);
  if (d < 60e3) return "刚刚";
  if (d < 3600e3) return Math.floor(d / 60e3) + " 分钟前";
  if (d < 86400e3) return Math.floor(d / 3600e3) + " 小时前";
  if (d < 7 * 86400e3) return Math.floor(d / 86400e3) + " 天前";
  const dt = new Date(ts);
  return `${dt.getMonth() + 1}月${dt.getDate()}日`;
}

// ---------- 通用弹层（确认 / 输入） ----------
function modal({ title, message, value, okText = "确定", danger = false, withInput = false }) {
  return new Promise((resolve) => {
    const scrim = el("div", "modal-scrim");
    const box = el("div", "modal");
    box.appendChild(el("h4", null, title));
    if (message) box.appendChild(el("p", null, message));
    let input = null;
    if (withInput) {
      input = el("input");
      input.value = value || "";
      input.style.cssText = "width:100%;background:var(--panel-2);border:1px solid var(--line);" +
        "color:var(--fg);border-radius:10px;padding:11px 12px;font-size:15px;outline:none;margin-bottom:12px";
      box.appendChild(input);
    }
    const actions = el("div", "modal-actions");
    const cancel = el("button", "btn", "取消");
    const ok = el("button", "btn " + (danger ? "danger" : "primary"), okText);
    actions.appendChild(cancel);
    actions.appendChild(ok);
    box.appendChild(actions);
    scrim.appendChild(box);
    document.body.appendChild(scrim);
    if (input) { input.focus(); input.select(); }

    const close = (v) => { document.body.removeChild(scrim); resolve(v); };
    cancel.addEventListener("click", () => close(null));
    ok.addEventListener("click", () => close(withInput ? (input.value || "") : true));
    scrim.addEventListener("click", (e) => { if (e.target === scrim) close(null); });
    document.addEventListener("keydown", function onKey(e) {
      if (e.key === "Escape") { document.removeEventListener("keydown", onKey); close(null); }
      if (e.key === "Enter" && withInput) { document.removeEventListener("keydown", onKey); close(input.value || ""); }
    });
  });
}

// ---------- 侧栏：会话列表 ----------
function openSidebar() { sidebarEl.classList.add("open"); scrimEl.classList.add("show"); }
function closeSidebar() { sidebarEl.classList.remove("open"); scrimEl.classList.remove("show"); }

function renderConvList() {
  convListEl.innerHTML = "";
  const kw = convSearchEl ? convSearchEl.value : "";
  const list = store.search(kw);
  if (!list.length) {
    convListEl.appendChild(el("div", "side-empty", kw ? "没有匹配的对话" : "还没有对话，点上方「＋ 新对话」开始"));
    return;
  }
  for (const c of list) {
    const item = el("div", "conv-item" + (c.id === state.convId ? " active" : ""));
    const body = el("div", "cbody");
    body.appendChild(el("div", "ctitle", c.title || "新对话"));
    const sub = `${c.messages.length} 条 · ${relTime(c.updatedAt)}`;
    body.appendChild(el("div", "ctime", sub));
    item.appendChild(body);

    const more = el("button", "cmore", "⋯");
    more.title = "更多操作";
    more.addEventListener("click", async (e) => {
      e.stopPropagation();
      const act = await modal({
        title: c.title || "新对话",
        message: "选择操作：",
        okText: "重命名",
      });
      if (act === null) return;                       // 取消
      const name = await modal({ title: "重命名对话", value: c.title || "", withInput: true, okText: "保存" });
      if (name === null) return;
      store.rename(c.id, name);
      renderConvList();
      if (c.id === state.convId) updateHeaderTitle();
      toast("已重命名");
    });
    // 长按/右键删除（桌面右键，移动端用长按）
    const removeConv = () => deleteConversation(c);
    item.addEventListener("contextmenu", (e) => { e.preventDefault(); removeConv(); });
    let pressTimer = null;
    item.addEventListener("touchstart", () => { pressTimer = setTimeout(removeConv, 650); }, { passive: true });
    item.addEventListener("touchend", () => clearTimeout(pressTimer));
    item.addEventListener("touchmove", () => clearTimeout(pressTimer));
    item.addEventListener("click", () => switchConv(c.id));

    item.appendChild(more);
    convListEl.appendChild(item);
  }
}

async function deleteConversation(conversation, fromHistory = false) {
  const ok = await modal({
    title: "删除对话",
    message: `确定删除「${conversation.title || "新对话"}」？仅由本对话形成的自动记忆也会撤回。此操作不可恢复。`,
    okText: "删除", danger: true,
  });
  if (!ok) return;
  const id = conversation.id;
  if (store.remove(id) === "failed") { toast("对话删除失败，请检查本机存储后重试。"); return; }
  if (state.live?.convId === id) stopGeneration();
  agentFiles.delete(id);
  if (id === state.convId) {
    state.convId = store.currentId;
    navigate("#/c/" + state.convId, true);
  } else if (fromHistory) handleRoute();
  renderConvList();
  toast("已删除");
  retryMemoryInBackground();
}

function switchConv(id) {
  if (state.generating) stopGeneration();
  store.setCurrent(id);
  state.convId = id;
  renderConvList();
  updateHeaderTitle();
  renderChat();
  closeSidebar();
  navigate("#/c/" + id, true);
}

function newConv() {
  if (state.generating) stopGeneration();
  const c = store.create();
  state.convId = c.id;
  renderConvList();
  updateHeaderTitle();
  renderChat();
  closeSidebar();
  navigate("#/c/" + c.id, true);
  inputEl.focus();
}

function updateHeaderTitle() {
  const c = store.get(state.convId);
  if (convTitleEl) convTitleEl.textContent = c && c.messages.length ? (c.title || "") : "";
}

// ---------- 路由（hash） ----------
function showView(name) {
  viewChat.classList.toggle("active", name === "chat");
  viewPage.classList.toggle("active", name === "page");
}
function navigate(hash, replace = false) {
  if (replace) history.replaceState(null, "", hash);
  else location.hash = hash;
  if (replace) handleRoute();
}
function handleRoute() {
  const h = location.hash || "";
  if (h !== "#/history") pageBody.classList.remove("history-container");
  const appHeader = document.querySelector(".main > header");
  if (appHeader) appHeader.hidden = h === "#/history";
  const mConv = h.match(/^#\/c\/([\w-]+)/);
  const mDoc = h.match(/^#\/doc\/(\w+)/);
  if (h === "#/history") {
    pageBody.classList.add("history-container");
    showView("page"); pageBody.innerHTML = "";
    pageBody.appendChild(renderHistoryPage()); pageBody.scrollTop = 0;
    return;
  }
  if (mDoc) {
    // 「关于」已并入设置页：老书签/旧链接仍指向 #/doc/about，重定向过去而不是
    // 落到"文档占位"页 —— pages.js 里已经没有这个 key 了。
    if (mDoc[1] === "about") return navigate("#/settings", true);
    showView("page");
    pageBody.innerHTML = "";
    pageBody.appendChild(renderDocPage(mDoc[1], {
      onBack: () => navigate("#/c/" + state.convId),
      navigate,
    }));
    pageBody.scrollTop = 0;
    return;
  }
  if (/^#\/settings/.test(h)) {
    showView("page");
    pageBody.innerHTML = "";
    pageBody.appendChild(renderSettingsPage({
      onBack: () => navigate("#/c/" + state.convId),
      navigate,
      // 设置页的表单很长，卡片底部那行 .sub 提示常落在折叠线以下；
      // 把外壳的 toast 传下去，按钮的反馈才真正可见（样式仍是同一套）。
      toast,
      apiKeyError: state.apiKeyError,
    }));
    pageBody.scrollTop = 0;
    void refreshProviderBadge();
    return;
  }
  if (mConv && store.get(mConv[1])) {
    state.convId = mConv[1];
    store.setCurrent(mConv[1]);
    showView("chat");
    renderConvList();
    updateHeaderTitle();
    renderChat();
    // 每次回到对话页都重算：用户可能刚在设置页配好了 Key，
    // 若只在启动时算一次，配完返回仍会看到那条引导条（真实反馈过）。
    void loadProviders();
    return;
  }
  // 默认：当前对话
  state.convId = store.currentId || store.create().id;
  showView("chat");
  navigate("#/c/" + state.convId, true);
}

function historySubtitle(conversation) {
  const result = [...conversation.messages].reverse().find((message) =>
    message.role === "assistant" && message.meta?.displayResults?.length)?.meta.displayResults[0];
  if (result?.kind === "emu_routing") return `${(result.records || []).length} 条交路记录`;
  if (result?.kind === "train_schedule") {
    const route = result.from_station && result.to_station
      ? `${result.from_station} → ${result.to_station}` : "";
    return route || `${result.train_code || UI_COPY.schedule.source} · ${result.date || ""}`;
  }
  if (result?.kind === "station_screen") {
    const st = result.station || result.station_name || "车站";
    const dt = result.date || result.train_date || "";
    return dt ? `${st}大屏 · ${dt}` : `${st}大屏`;
  }
  if (result?.kind === "rail_news") return ["铁路新闻", result.keyword].filter(Boolean).join(" · ");
  if (result?.kind === "rail_route") {
    const from = result.from_station || result.origin || "";
    const to = result.to_station || result.destination || "";
    return from && to ? `${from} → ${to}` : (result.line_name || "铁路径路");
  }
  if (result?.kind === "raillog_summary") return "运转本概览";
  if (result?.kind === "raillog_draft") return "运转记录草稿";
  if (result?.kind === "spotting_window") {
    const st = result.station || result.query?.station_or_spot || "拍车";
    return `${st} · 拍车窗口`;
  }
  if (result?.kind === "transfer_plan") {
    const from = result.origin || result.query?.origin || "";
    const to = result.destination || result.query?.destination || "";
    return from && to ? `${from} → ${to} 联程` : "联程方案";
  }
  if (result?.kind === "memory_candidates") return "个人记忆草稿";
  if (result?.kind === "memory_results") return "相关个人记忆";
  const question = [...conversation.messages].reverse().find((message) => message.role === "user")?.content || "";
  return question.length > 24 ? `${question.slice(0, 24)}…` : question;
}

function renderHistoryPage() {
  const root = el("section", "history-page");
  const header = el("div", "history-header");
  const back = el("button", "history-back"); back.type = "button";
  back.addEventListener("click", () => navigate("#/c/" + state.convId));
  back.appendChild(icon("back")); header.append(back, el("strong", "", UI_COPY.history.title));
  const close = el("button", "history-close"); close.type = "button"; close.appendChild(icon("close"));
  close.addEventListener("click", () => navigate("#/c/" + state.convId)); header.append(close); root.appendChild(header);
  const search = document.createElement("input"); search.type = "search"; search.placeholder = UI_COPY.history.search;
  search.className = "history-search"; root.appendChild(search);
  const create = el("button", "history-create", UI_COPY.history.create); create.type = "button";
  create.prepend(icon("add"));
  create.addEventListener("click", () => newConv()); root.appendChild(create);
  const list = el("div", "history-list"); root.appendChild(list);
  const footer = el("div", "history-footer");
  const settings = el("button", "", UI_COPY.history.settings); settings.type = "button";
  settings.prepend(icon("settings")); settings.addEventListener("click", () => navigate("#/settings"));
  const help = el("button", "", UI_COPY.history.help); help.type = "button";
  help.prepend(icon("help")); help.addEventListener("click", () => navigate("#/doc/help"));
  footer.append(settings, help); root.appendChild(footer);
  const render = () => {
    list.replaceChildren();
    const now = new Date(); const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const groups = new Map();
    for (const conversation of store.search(search.value)) {
      const day = new Date(conversation.updatedAt || 0); const start = new Date(day.getFullYear(), day.getMonth(), day.getDate()).getTime();
      const label = start >= todayStart ? UI_COPY.history.today : start >= todayStart - 86400000 ? UI_COPY.history.yesterday : UI_COPY.history.earlier;
      if (!groups.has(label)) groups.set(label, []); groups.get(label).push(conversation);
    }
    for (const label of [UI_COPY.history.today, UI_COPY.history.yesterday, UI_COPY.history.earlier]) {
      const conversations = groups.get(label) || []; if (!conversations.length) continue;
      list.appendChild(el("h3", "history-group-title", label));
      for (const conversation of conversations) {
        const item = el("article", "history-item" + (conversation.id === state.convId ? " active" : ""));
        const select = el("button", "history-select"); select.type = "button";
        const title = conversation.title || "新对话";
        const subtitle = historySubtitle(conversation);
        select.appendChild(el("strong", "", title));
        if (subtitle && subtitle.replace(/^(查看|查询|看看)/, "") !== title) {
          select.appendChild(el("span", "", subtitle));
        }
        select.addEventListener("click", () => switchConv(conversation.id));
        const more = el("button", "history-more"); more.type = "button"; more.appendChild(icon("more"));
        more.addEventListener("click", () => showHistoryActions(conversation));
        item.append(select, more); list.appendChild(item);
      }
    }
    if (!list.childElementCount) list.appendChild(el("div", "history-empty", UI_COPY.history.noMatches));
  };
  search.addEventListener("input", render); render();
  return root;
}

function showHistoryActions(conversation) {
  const scrim = el("div", "history-action-scrim");
  const panel = el("div", "history-action-panel");
  panel.appendChild(el("div", "history-action-title", UI_COPY.history.operations));
  const rename = el("button", "history-rename", UI_COPY.history.rename); rename.type = "button";
  rename.prepend(icon("edit"));
  rename.addEventListener("click", async () => {
    scrim.remove(); const title = await modal({ title: "重命名对话", value: conversation.title || "", withInput: true, okText: "保存" });
    if (title === null) return; store.rename(conversation.id, title); handleRoute(); renderConvList();
  });
  const remove = el("button", "danger", UI_COPY.history.delete); remove.type = "button";
  remove.prepend(icon("trash"));
  remove.addEventListener("click", () => { scrim.remove(); return deleteConversation(conversation, true); });
  const cancel = el("button", "history-action-cancel", UI_COPY.history.cancel); cancel.type = "button"; cancel.addEventListener("click", () => scrim.remove());
  panel.append(rename, remove); scrim.append(panel, cancel); scrim.addEventListener("click", (event) => { if (event.target === scrim) scrim.remove(); });
  document.body.appendChild(scrim);
}
window.addEventListener("hashchange", handleRoute);

// ---------- 对话渲染 ----------
/** 取 [0, upto) 的消息作为 history（不含当前待发消息）。
 *  被中断（stopped）或出错（error）的助手消息**不进入上下文**：
 *  把半截回答当完整历史回传会污染后续轮次。
 */
function buildHistory(messages, upto) {
  return messages.slice(0, upto)
    .filter((m) => (m.role === "user" || m.role === "assistant") && String(m.content || "").trim())
    .filter((m) => !(m.role === "assistant" && m.meta && (m.meta.stopped || m.meta.error)))
    .slice(-40)
    .map((m) => ({ role: m.role, content: historyText(m === messages[upto - 1] ? newsText(m, true) : m.content) }));
}
function updateCtxInfo(messages) {
  if (!ctxEl) return;
  const msgs = messages || (store.get(state.convId) || {}).messages || [];
  const turns = msgs.filter((m) => m.role === "user").length;
  ctxEl.textContent = turns ? `上下文：${turns} 轮` : "";
}

function actionBtn(label, title, onClick) {
  const b = el("button", null, label);
  const asset = label === "复制" ? "copy" : label === "重新生成" ? "refresh" : null;
  if (asset) { b.textContent = ""; b.append(icon(asset), document.createTextNode(label)); }
  b.title = title || label;
  b.addEventListener("click", onClick);
  return b;
}

function icon(name, cls = "") {
  const img = document.createElement("img");
  img.className = `ui-icon ${cls}`.trim();
  img.src = name === "train-logo" ? "assets/brand/new-logo-original.png" : `assets/icons/${name}.svg`;
  if (name === "train-logo") img.style.filter = "none";
  img.alt = "";
  img.setAttribute("aria-hidden", "true");
  return img;
}

function renderUserRow(msg, index) {
  const row = el("div", "row user");
  const line = el("div", "user-message-line");
  line.appendChild(el("div", "bubble", msg.content));
  const avatar = el("span", "user-avatar"); avatar.appendChild(icon("person")); line.appendChild(avatar);
  row.appendChild(line);
  const actions = el("div", "actions");
  actions.appendChild(actionBtn("复制", "复制这条提问", () => copyText(msg.content)));
  actions.appendChild(actionBtn("编辑", "修改后重新发送（此后的消息将被丢弃）",
    () => startEdit(index, row, msg)));
  row.appendChild(actions);
  return row;
}

function renderAgentTrace(container, steps, streaming = false) {
  if (!container) return;
  const list = Array.isArray(steps) ? steps : [];
  if (!list.length) {
    container.hidden = true;
    container.replaceChildren();
    return;
  }
  const userToggled = container.dataset.userToggled === "true";
  const wasOpen = container.open;
  container.hidden = false;
  container.classList.toggle("is-streaming", !!streaming);

  const running = list.find((s) => s.status === "running");
  const totalMs = list.reduce((sum, s) => sum + (typeof s.duration_ms === "number" ? s.duration_ms : 0), 0);
  const summaryText = streaming && running
    ? `正在执行 · ${running.label || running.tool}${running.summary ? "（" + running.summary + "）" : ""}`
    : `已查 ${list.length} 项数据源${totalMs > 0 ? ` · ${(totalMs / 1000).toFixed(totalMs < 1000 ? 2 : 1)}s` : ""}`;

  const summary = el("summary", "agent-trace-summary", summaryText);
  const body = el("div", "agent-trace-list");
  for (const step of list) {
    const status = step.status || "ok";
    const row = el("div", `agent-trace-step trace-${status}`);
    const mark = status === "running" ? "◌" : status === "error" ? "✕" : status === "empty" ? "○" : "✓";
    row.appendChild(el("span", "agent-trace-mark", mark));
    row.appendChild(el("span", "agent-trace-label", step.label || step.tool || "工具调用"));
    if (step.summary) row.appendChild(el("span", "agent-trace-detail", step.summary));
    if (typeof step.duration_ms === "number") {
      row.appendChild(el("span", "agent-trace-ms", `${Math.round(step.duration_ms)}ms`));
    }
    body.appendChild(row);
  }
  container.replaceChildren(summary, body);
  if (!userToggled) {
    container.open = !!streaming;
  } else {
    container.open = wasOpen;
  }
}

function appendTrainMetaBadges(container, result) {
  const meta = extractTrainMeta(result);
  if (!meta) return;
  const label = meta.tier_label || meta.prefix;
  if (label) {
    container.appendChild(el("span", `tier-badge tier-${tierBadgeTone(meta.tier)}`, label));
  }
  const oldCode = meta.reform_alias && meta.reform_alias.old;
  const currentCode = meta.code || (result && result.train_code) || "";
  if (oldCode && oldCode !== currentCode) {
    container.appendChild(el("span", "reform-pill", `原 ${oldCode}`));
  }
}

function renderAssistantRow(msg, index) {
  const row = el("div", "row assistant");
  const bubble = el("div", "bubble");
  const meta = msg.meta || {};

  const intent = el("div", "intent", intentLabel(meta.intent));
  if (meta.questionType && meta.questionType !== "realtime") {
    intent.appendChild(el("span", "qtype " + meta.questionType,
      meta.questionType === "knowledge" ? "知识型" : "混合型"));
  }
  bubble.appendChild(intent);

  const progress = el("div", "progress", "");
  bubble.appendChild(progress);
  const loadingCard = document.createElement("section");
  loadingCard.className = "query-loading";
  loadingCard.appendChild(el("span", "query-spinner"));
  loadingCard.appendChild(el("strong", "", UI_COPY.loading.title));
  loadingCard.appendChild(el("div", "query-loading-stage", UI_COPY.loading.stage));
  const skeletons = el("div", "query-skeletons");
  skeletons.appendChild(el("i", "")); skeletons.appendChild(el("i", "short"));
  loadingCard.appendChild(skeletons);
  const loadingFoot = el("div", "query-loading-foot", UI_COPY.loading.preserve);
  bubble.appendChild(loadingCard);
  bubble.appendChild(loadingFoot);
  if (!meta.streaming) loadingCard.hidden = true;

  const agentTrace = document.createElement("details");
  agentTrace.className = "agent-trace";
  agentTrace.addEventListener("toggle", () => {
    if (agentTrace.dataset.programmatic === "true") return;
    agentTrace.dataset.userToggled = "true";
  });
  agentTrace.dataset.programmatic = "true";
  renderAgentTrace(agentTrace, meta.toolSteps, !!meta.streaming);
  delete agentTrace.dataset.programmatic;
  bubble.appendChild(agentTrace);

  const structuredBox = el("div", "structured-results");
  const answerStart = renderReplyBlocks(structuredBox, meta, msg.content || "");
  bubble.appendChild(structuredBox);
  const ans = el("div", "md");
  ans.innerHTML = renderMarkdown((msg.content || "").slice(answerStart));
  if (ans.querySelector("table") || structuredBox.querySelector(".md table")) row.classList.add("has-table-answer");
  bubble.appendChild(ans);

  const stats = el("div", "stats", "");
  if (meta.usage || meta.latencyMs != null) stats.textContent = formatStats(meta);
  bubble.appendChild(stats);

  const hintBox = el("div");
  bubble.appendChild(hintBox);
  const sourcesBox = el("div");
  bubble.appendChild(sourcesBox);
  renderSources(sourcesBox, meta.sources);

  // 正文和来源优先；排查信息仍可展开查看。
  const logs = details("流程日志（意图 / 抽取 / 检索 / 生成）", []);
  const logBody = logs.querySelector(".fold-body");
  if (Array.isArray(meta.processLogs)) {
    for (const l of meta.processLogs) logBody.appendChild(el("div", "log-line", "· " + l));
  }
  bubble.appendChild(logs);

  const thinkPre = el("pre", null, meta.thinking || "");
  const thinkDetails = details("思考过程", [thinkPre]);
  if (!meta.thinking) thinkDetails.classList.add("hidden");
  bubble.appendChild(thinkDetails);

  if (meta.stopped) bubble.appendChild(el("div", "stopped-tag", "⏹ 已停止生成（内容可能不完整）"));
  // 上次生成途中被系统回收（本应用刻意**不用前台服务**：不为一个聊天应用去要保活权限）。
  // 本地只留下当时已经落盘的部分，如实说明，别让用户以为回答本来就这么短。
  //
  // 必须排除**此刻正在生成**的那一条：它同样带着 streaming 标记，但它是活的。
  // 这里曾经只判断 meta.streaming，而那条消息在流式开始时就渲染好了 —— 结果是每生成
  // 一次都立刻挂上「被中断」的提示，直到下次重渲染（切换对话）才消失。
  // 判据改用 state.live（登记"当前在生成哪条"），所以生成中途切走再切回来也不会误报。
  const live = !!(state.live && state.live.convId === state.convId
                  && state.live.index === index);
  if (meta.streaming && !live) {
    bubble.appendChild(el("div", "stopped-tag",
      "⏹ 上次回答在生成中被系统中断（应用切到后台后被回收），以上是当时已生成的部分。"
      + "可点「重新生成」重问一次。"));
  }
  // 模型因长度上限停止：如实标注，否则用户会以为内容本来就到这儿了
  if (meta.truncated) {
    bubble.appendChild(el("div", "truncate-note",
      "⚠️ 回答因输出长度上限被截断（内容不完整）。可在「⚙️ 设置 → 编辑」里调大「最大输出」，"
      + "或让问题更聚焦后重问。"));
  }
  if (meta.error) bubble.appendChild(buildConnectionError(meta.error, () => regenerate(index, msg.id)));

  const followups = followupQuestions(meta, row.classList.contains("has-table-answer") && !(meta.displayResults || []).length);
  let followupBox = null;
  if (followups.length && !meta.streaming && !meta.error) {
    followupBox = el("div", "followups");
    for (const question of followups) {
      const b = el("button", "followup", question.label);
      b.type = "button";
      if (question.icon) b.prepend(icon(question.icon));
      b.addEventListener("click", () => {
        inputEl.value = inputEl.value.trim()
          ? `${inputEl.value.trim()}\n${question.text}`
          : question.text;
        autoGrow();
        inputEl.focus();
      });
      followupBox.appendChild(b);
    }
    bubble.appendChild(followupBox);
  }

  row.appendChild(bubble);

  const actions = el("div", "actions");
  actions.appendChild(actionBtn("复制", "复制回答", () => copyText(newsText(msg))));
  actions.appendChild(actionBtn("分享", "分享这条回答（调起系统分享面板）", () => shareText(msg)));
  const regen = actionBtn("重新生成", "丢弃这条回答并重新生成", () => regenerate(index));
  regen.disabled = state.generating;
  actions.appendChild(regen);
  row.appendChild(actions);
  if (row.classList.contains("has-table-answer")) {
    row.appendChild(el("div", "reading-guidance", UI_COPY.reading.guidance));
  }

  const refs = { row, intent, progress, loadingCard, loadingFoot, loadingStage: loadingCard.querySelector(".query-loading-stage"), recognized: "", agentTrace, ans, structuredBox, answerStart, stats, logBody, thinkPre, thinkDetails, bubble, hintBox, sourcesBox, actions, followupBox };
  syncStructuredPresentation(refs, meta);

  return refs;
}

function syncStructuredPresentation(refs, meta) {
  const hasStructured = !!refs.structuredBox.childElementCount;
  const results = meta.displayResults || [];
  const isScheduleResult = results.some((result) => result.kind === "train_schedule");
  const isRoutingResult = results.some((result) => result.kind === "emu_routing");
  const isEmptyResult = results.some((result) => result.kind === "empty");
  const isBatchResult = results.some((result) => result.kind === "train_schedule_batch");
  const isAliasResult = results.some((result) => result.kind === "rail_code_alias");
  const isFareResult = results.some((result) => result.kind === "ticket_fare");
  const isStationScreenResult = results.some((result) => result.kind === "station_screen");
  const isRailRouteResult = results.some((result) => result.kind === "rail_route");
  const isNewsResult = results.some((result) => result.kind === "rail_news");
  const isRailLogResult = results.some((result) =>
    result.kind === "raillog_summary" || result.kind === "raillog_draft");
  const isSpottingResult = results.some((result) => result.kind === "spotting_window");
  const isTransferResult = results.some((result) => result.kind === "transfer_plan");
  const hasConnectionError = !!meta.error || !!refs.bubble.querySelector(".connection-error");
  const isLoading = !!meta.streaming && !hasConnectionError && !hasStructured && meta.intent !== "file_tool";
  const isWideResult = !!refs.structuredBox.querySelector(".batch-card, .empty-routing-card");
  refs.row.classList.toggle("has-structured", hasStructured);
  refs.row.classList.toggle("has-schedule-result", isScheduleResult);
  refs.row.classList.toggle("has-routing-result", isRoutingResult);
  refs.row.classList.toggle("has-empty-result", isEmptyResult);
  refs.row.classList.toggle("has-batch-result", isBatchResult);
  refs.row.classList.toggle("has-alias-result", isAliasResult);
  refs.row.classList.toggle("has-fare-result", isFareResult);
  refs.row.classList.toggle("has-station-screen-result", isStationScreenResult);
  refs.row.classList.toggle("has-rail-route-result", isRailRouteResult);
  refs.row.classList.toggle("has-news-result", isNewsResult);
  refs.row.classList.toggle("has-raillog-result", isRailLogResult);
  refs.row.classList.toggle("has-spotting-window-result", isSpottingResult);
  refs.row.classList.toggle("has-transfer-plan-result", isTransferResult);
  refs.row.classList.toggle("has-connection-error", hasConnectionError);
  refs.row.classList.toggle("has-loading", isLoading);
  refs.row.classList.toggle("has-wide-result", isWideResult);
  refs.intent.classList.toggle("hidden", hasStructured || hasConnectionError || isLoading);
  refs.stats.hidden = hasStructured || hasConnectionError || isLoading;
  refs.sourcesBox.hidden = hasStructured || hasConnectionError || isLoading;
  refs.logBody.parentElement.hidden = hasStructured || hasConnectionError || isLoading;
  refs.thinkDetails.hidden = hasStructured || hasConnectionError || isLoading;
  refs.loadingFoot.hidden = !isLoading;
  if (isLoading) {
    refs.row.insertBefore(refs.loadingCard, refs.actions);
    refs.row.insertBefore(refs.loadingFoot, refs.actions);
  }
  if (hasStructured) {
    const before = refs.bubble;
    if (refs.agentTrace && !refs.agentTrace.hidden) {
      refs.row.insertBefore(refs.agentTrace, before);
    }
    refs.row.insertBefore(refs.structuredBox, before);
    if (refs.followupBox) refs.row.insertBefore(refs.followupBox, refs.actions.nextSibling);
  } else if (!isLoading) {
    if (refs.agentTrace && refs.agentTrace.parentElement !== refs.bubble) {
      refs.bubble.insertBefore(refs.agentTrace, refs.ans);
    }
    refs.bubble.hidden = false;
  }
}

function classifyConnectionError(message) {
  const text = String(message || "").toLowerCase();
  if (/未配置|尚未配置|未填写|missing.*(?:key|config)|not configured|base_url|非公网|地址被拒绝/.test(text)) return "configuration";
  if (/\b401\b|invalid[_ ](?:api[_ ])?key|incorrect.*api.*key|密钥无效|认证失败|鉴权失败|unauthorized/.test(text)) return "auth";
  if (text.includes("timeout") || text.includes("connect") || text.includes("网络") || text.includes("连接")) return "network";
  return "service";
}

function sanitizeConnectionError(message) {
  let safe = String(message || "连接失败").replace(/sk-[A-Za-z0-9_-]{8,}/g, "[已隐藏]");
  const key = activeCloudEntry()?.key;
  if (key && key.length >= 8) safe = safe.split(key).join("[已隐藏]");
  return safe;
}

function buildConnectionError(message, retry) {
  const retraction = message === RETRACTION_ERROR || message === RETRACTION_AUTH;
  const kind = retraction ? "service" : classifyConnectionError(message);
  const card = el("section", "connection-error");
  const titleRow = el("div", "connection-title-row");
  titleRow.append(icon("cloud-error", "connection-icon"), el("strong", "connection-error-title", retraction ? "正在等待记忆同步" : ({ configuration: "请检查云端模型配置", auth: "模型认证失败，请检查 API Key", network: "网络连接失败，请稍后重试", service: UI_COPY.error.title })[kind]));
  card.appendChild(titleRow);
  card.appendChild(el("div", "connection-error-copy", retraction ? message : UI_COPY.error.message));
  const actions = el("div", "connection-error-actions");
  const retryButton = el("button", "connection-retry", UI_COPY.error.retry); retryButton.type = "button";
  retryButton.addEventListener("click", () => retry && retry());
  const settingsButton = el("button", "connection-settings", UI_COPY.error.settings); settingsButton.type = "button";
  if (kind === "service" || kind === "network") settingsButton.textContent = "查看错误详情";
  settingsButton.addEventListener("click", () => {
    if (kind === "service" || kind === "network") { detailsEl.open = !detailsEl.open; return; }
    if (kind === "auth") state.apiKeyError = { provider: activeCloudEntry()?.id || "", message: UI_COPY.error.invalidKey };
    navigate("#/settings");
  });
  actions.append(retryButton, settingsButton); card.appendChild(actions);
  const detailsEl = document.createElement("details");
  detailsEl.appendChild(el("summary", "", UI_COPY.error.details));
  detailsEl.appendChild(el("pre", "", sanitizeConnectionError(message)));
  card.appendChild(detailsEl);
  if (kind === "auth") {
    card.appendChild(el("label", "connection-key-label", UI_COPY.error.keyLabel));
    const field = document.createElement("input"); field.type = "password"; field.disabled = true;
    field.value = "••••••••••••••••"; field.className = "connection-key-invalid";
    card.appendChild(field); card.appendChild(el("div", "connection-key-error", UI_COPY.error.invalidKey));
  }
  return card;
}

// Render finalized Markdown blocks and interactive cards in wire order. The
// open tail stays in refs.ans so text deltas don't rebuild interactive controls.
function renderReplyBlocks(container, requestMeta, answer) {
  container.replaceChildren();
  let cursor = 0;
  for (const result of requestMeta.displayResults || []) {
    const offset = result.answer_offset_utf16;
    if (Number.isInteger(offset) && offset >= cursor && offset <= answer.length
        && !(answer.charCodeAt(offset) >= 0xdc00 && answer.charCodeAt(offset) <= 0xdfff)) {
      const text = answer.slice(cursor, offset);
      if (text.trim()) {
        const part = el("div", "md");
        part.innerHTML = renderMarkdown(text);
        container.appendChild(part);
      }
      cursor = offset;
    }
    if (result.kind === "train_comparison") {
      container.appendChild(renderComparison(result, {
        el, sendStructuredAction, followup: draft => {
          inputEl.value = draft;
          autoGrow();
          inputEl.focus();
        },
      }));
      continue;
    }
    if (result.kind === "photo_spots") {
      const card = el("section", "schedule-card photo-spots-card");
      card.appendChild(el("strong", "schedule-head", [result.scope, "拍车机位"].filter(Boolean).join(" · ")));
      const spots = result.clean_spots || [];
      const entries = spots.length ? spots : (result.documents || []);
      for (const item of entries) {
        const url = safeHttpSource(item.url);
        const link = el(url ? "a" : "div", "photo-spot-link", [item.city, item.name || item.title].filter(Boolean).join(" · "));
        if (url) {
          link.href = url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
        }
        card.appendChild(link);
      }
      container.appendChild(card);
      continue;
    }
    if (result.kind === "error") {
      container.appendChild(el("div", "schedule-card", result.message || "查询失败"));
      continue;
    }
    if (result.kind === "empty") {
      const card = el("section", "schedule-card empty-routing-card");
      const mark = el("div", "empty-routing-mark");
      for (const iconName of ["train-empty", "search-empty"]) {
        const image = document.createElement("img"); image.src = `./assets/icons/${iconName}.svg`;
        image.alt = ""; mark.appendChild(image);
      }
      card.appendChild(mark);
      card.appendChild(el("strong", "empty-routing-title", UI_COPY.empty.title));
      card.appendChild(el("div", "empty-routing-copy", UI_COPY.empty.message));
      const dateLabel = result.date ? `${result.date.slice(5).replace("-", "月")}日` : "选择日期";
      const datePill = el("div", "empty-routing-date"); datePill.append(icon("calendar"), document.createTextNode(dateLabel));
      card.appendChild(datePill);
      const actions = el("div", "empty-routing-actions");
      const dateInput = document.createElement("input"); dateInput.type = "date";
      dateInput.className = "visually-hidden-date"; dateInput.value = result.date || "";
      dateInput.addEventListener("change", () => {
        sendStructuredAction({ kind: "emu_routing", query: result.query, date: dateInput.value },
          `查询 ${dateInput.value} 的交路记录`);
      });
      const change = el("button", "routing-batch", UI_COPY.empty.changeDate); change.type = "button";
      change.addEventListener("click", () => {
        if (dateInput.showPicker) dateInput.showPicker(); else dateInput.click();
      });
      const recent = el("button", "routing-recent", UI_COPY.empty.recent); recent.type = "button";
      recent.addEventListener("click", () => sendStructuredAction(
        { kind: "emu_routing", query: result.query, date: null }, "查看最近交路记录"));
      actions.append(change, recent, dateInput); card.appendChild(actions);
      card.appendChild(el("div", "empty-routing-foot", UI_COPY.empty.historyNote));
      container.appendChild(card);
      continue;
    }
    if (result.kind === "train_schedule_batch") {
      const card = el("section", "schedule-card batch-card");
      let retry = null;
      let retainedNote = null;
      const items = result.items || [];
      const succeeded = items.filter((item) => item.status === "success").length;
      const head = el("div", "schedule-head"); head.appendChild(el("strong", "", UI_COPY.batch.title));
      head.appendChild(el("span", "batch-count", `${succeeded} / ${items.length} ${UI_COPY.batch.returned}`)); card.appendChild(head);
      for (const item of items) {
        const row = el("div", "batch-item");
        const label = item.requested_train_code ? `${item.requested_train_code} → ${item.train_code}` : item.train_code || "—";
      row.appendChild(el("span", "", label));
        const status = el("span", item.status === "success" ? "batch-ok" : "batch-failed");
        status.append(icon(item.status === "success" ? "check" : "warning"), document.createTextNode(item.status === "success" ? UI_COPY.batch.found : UI_COPY.batch.pending));
        row.appendChild(status);
        card.appendChild(row);
      }
      const failed = items.filter((item) => item.status === "failed" && item.train_code).map((item) => item.train_code);
      if (failed.length) {
        retry = el("button", "routing-batch", `${UI_COPY.batch.retry} ${failed.join("、")}`); retry.type = "button";
        retry.addEventListener("click", () => sendStructuredAction(
          { kind: "train_schedule_batch", trains: failed, date: items.find((item) => item.date)?.date || null },
          `重试 ${failed.join("、")} 的时刻查询`,
        ));
        retainedNote = el("div", "batch-retain", UI_COPY.batch.retained);
      }
      container.appendChild(card);
      if (retry) container.appendChild(retry);
      if (retainedNote) container.appendChild(retainedNote);
      continue;
    }
    if (result.kind === "rail_code_alias") {
      const card = el("section", "schedule-card alias-card");
      const head = el("div", "schedule-head");
      const titleWrap = el("div", "schedule-code-wrap");
      titleWrap.appendChild(el("strong", "schedule-code", result.query || "新旧车次对照"));
      titleWrap.appendChild(el("span", "reform-pill", "新旧车次对照"));
      head.appendChild(titleWrap);
      const items = Array.isArray(result.items) ? result.items : [];
      head.appendChild(el("span", "schedule-example", items.length ? `共 ${items.length} 条` : "未匹配"));
      card.appendChild(head);
      if (result.ambiguous) {
        card.appendChild(el("div", "alias-warning", "⚠ 该车次存在新旧重号，请按始发终到区间核对。"));
      }
      if (!items.length) {
        card.appendChild(el("div", "schedule-note", result.note || "未在对照表中找到该车次的改号记录。"));
      } else {
        const listEl = el("div", "alias-list");
        for (const item of items) {
          const row = el("div", "alias-row");
          const main = el("div", "alias-main");
          const codes = el("div", "alias-codes");
          codes.appendChild(el("span", "alias-old", item.old_code || "—"));
          codes.appendChild(el("span", "alias-arrow", "→"));
          codes.appendChild(el("strong", "alias-new", item.new_code || "—"));
          if (item.new_tier_label || item.new_tier) {
            codes.appendChild(el("span", `tier-badge tier-${tierBadgeTone(item.new_tier)}`,
              item.new_tier_label || item.new_tier));
          }
          main.appendChild(codes);
          const subParts = [];
          if (item.origin || item.destination) {
            subParts.push(`${item.origin || "—"} → ${item.destination || "—"}`);
          }
          if (item.effective_date) subParts.push(`生效 ${item.effective_date}`);
          if (subParts.length) main.appendChild(el("div", "alias-sub", subParts.join(" · ")));
          row.appendChild(main);
          if (item.new_code) {
            const btn = el("button", "alias-action", "查时刻");
            btn.type = "button";
            btn.addEventListener("click", () => sendStructuredAction(
              { kind: "train_schedule_batch", trains: [item.new_code], date: null },
              `查询 ${item.new_code} 的时刻表`,
            ));
            row.appendChild(btn);
          }
          listEl.appendChild(row);
        }
        card.appendChild(listEl);
      }
      if (result.note && items.length) {
        card.appendChild(el("div", "schedule-note", result.note));
      }
      if (Array.isArray(result.sources) && result.sources.length) {
        const srcRow = el("div", "schedule-source");
        srcRow.appendChild(el("span", "", result.sources.join(" · ")));
        card.appendChild(srcRow);
      }
      container.appendChild(card);
      continue;
    }
    if (result.kind === "station_screen") {
      container.appendChild(renderStationScreenCard(result));
      continue;
    }
    if (result.kind === "rail_news") {
      container.appendChild(renderRailNewsCard(result, { el, sendStructuredAction }));
      continue;
    }
    if (result.kind === "rail_route") {
      container.appendChild(renderRailRouteCard(result, { el, appendCardSources, apiBase: API_BASE }));
      continue;
    }
    if (result.kind === "data_export") {
      container.appendChild(renderDataExportCard(result, { apiBase: API_BASE }));
      continue;
    }
    if (result.kind === "raillog_summary") {
      container.appendChild(renderRailLogSummaryCard(result));
      continue;
    }
    if (result.kind === "raillog_draft") {
      container.appendChild(renderRailLogDraftCard(result));
      continue;
    }
    if (result.kind === "spotting_window") {
      container.appendChild(renderSpottingWindowCard(result));
      continue;
    }
    if (result.kind === "transfer_plan") {
      container.appendChild(renderTransferPlanCard(result));
      continue;
    }
    if (result.kind === "memory_candidates") {
      container.appendChild(renderMemoryCandidatesCard(result));
      continue;
    }
    if (result.kind === "memory_results") {
      container.appendChild(renderMemoryResultsCard(result));
      continue;
    }
    if (result.kind === "ticket_fare") {
      const card = el("section", "schedule-card fare-card");
      const head = el("div", "schedule-head");
      const titleWrap = el("div", "schedule-code-wrap");
      titleWrap.appendChild(el("strong", "schedule-code", result.train_code || "票价与余票"));
      appendTrainMetaBadges(titleWrap, result);
      head.appendChild(titleWrap);
      head.appendChild(el("span", "schedule-example",
        result.fare_basis === "published" ? "公布票价" : "执行票价"));
      card.appendChild(head);
      card.appendChild(el("div", "schedule-route",
        `${result.from_station || "—"} → ${result.to_station || "—"}`));
      const meta = el("div", "schedule-meta");
      if (result.date) {
        const dateEl = el("span", "");
        dateEl.append(icon("calendar"), document.createTextNode(result.date.slice(5).replace("-", "月") + "日"));
        meta.appendChild(dateEl);
      }
      if (result.start_time || result.arrive_time) {
        const timeEl = el("span", "");
        timeEl.append(icon("clock"), document.createTextNode(`${result.start_time || "--"} - ${result.arrive_time || "--"}`));
        meta.appendChild(timeEl);
      }
      if (result.duration) meta.appendChild(el("span", "", result.duration));
      if (meta.childNodes.length) card.appendChild(meta);
      const priceMap = new Map();
      for (const p of result.prices || []) {
        if (p && p.seat) priceMap.set(p.seat, p);
      }
      const availSeats = (result.availability && Array.isArray(result.availability.seats))
        ? result.availability.seats : [];
      const seatNames = [...new Set([...availSeats.map((s) => s.seat), ...priceMap.keys()])].filter(Boolean);
      if (seatNames.length) {
        const grid = el("div", "fare-seats");
        for (const seat of seatNames) {
          const av = availSeats.find((s) => s.seat === seat);
          const pr = priceMap.get(seat);
          const pill = el("div", `fare-seat-pill${av && av.status ? " seat-" + av.status : ""}`);
          pill.appendChild(el("span", "fare-seat-name", seat));
          if (av && av.availability != null) {
            pill.appendChild(el("span", "fare-seat-avail", String(av.availability)));
          }
          if (pr && pr.amount != null) {
            pill.appendChild(el("strong", "fare-seat-price", `¥${pr.amount}`));
          }
          grid.appendChild(pill);
        }
        card.appendChild(grid);
      }
      if (result.error) card.appendChild(el("div", "error-box", result.error));
      if (result.note) card.appendChild(el("div", "schedule-note", result.note));
      container.appendChild(card);
      continue;
    }
    if (result.kind === "emu_routing") {
      const routeCard = el("section", "schedule-card routing-card");
      const routeHead = el("div", "schedule-head");
      const routeTitleWrap = el("div", "schedule-code-wrap");
      routeTitleWrap.appendChild(el("strong", "schedule-code", result.query || UI_COPY.routing.title));
      appendTrainMetaBadges(routeTitleWrap, result);
      routeHead.appendChild(routeTitleWrap);
      routeHead.appendChild(el("span", "schedule-example", ""));
      routeCard.appendChild(routeHead);
      if (result.focus_date) routeCard.appendChild(el("div", "routing-date", `${result.focus_date.slice(5).replace("-", "月")}日 · ${UI_COPY.routing.label}`));
      const timeNote = el("div", "schedule-note"); timeNote.append(icon("clock"), document.createTextNode(result.time_semantics || UI_COPY.routing.timeSemantics));
      routeCard.appendChild(timeNote);
      const table = document.createElement("table");
      const thead = document.createElement("thead"); const header = document.createElement("tr");
      UI_COPY.routing.columns.forEach((label) => header.appendChild(el("th", "", label)));
      thead.appendChild(header); table.appendChild(thead);
      const body = document.createElement("tbody");
      for (const record of result.records || []) {
        const row = document.createElement("tr");
        const codeCell = document.createElement("td");
        const jump = document.createElement("button"); jump.type = "button"; jump.className = "routing-jump";
        jump.textContent = record.train_code || "—";
        codeCell.appendChild(jump); row.appendChild(codeCell);
        const timeCell = el("td", "routing-record-cell");
        const time = el("strong", "routing-record-time", `${record.time || "—"}${record.date && record.date !== result.focus_date ? ` · ${record.date}` : ""}`);
        const lookup = el("button", "routing-record-link", "查看该车次时刻");
        lookup.type = "button";
        lookup.appendChild(icon("chevron-right"));
        const openSchedule = () => sendStructuredAction(
          { kind: "train_schedule_batch", trains: [record.train_code], date: result.focus_date || record.date || null },
          `查询 ${record.train_code} 的时刻表`,
        );
        jump.addEventListener("click", openSchedule);
        lookup.addEventListener("click", openSchedule);
        timeCell.append(time, lookup); row.appendChild(timeCell);
        body.appendChild(row);
      }
      table.appendChild(body); const wrap = el("div", "schedule-table-wrap"); wrap.appendChild(table); routeCard.appendChild(wrap);
      const sourceRow = el("div", "schedule-source");
      const link = document.createElement("a"); link.href = routingSourceUrl(result.sources || []); link.target = "_blank";
      link.rel = "noopener noreferrer"; link.append(icon("link"), document.createTextNode(`rail.re · ${UI_COPY.routing.source}`)); sourceRow.appendChild(link);
      const detailsEl = appendRequestDetails(result, requestMeta, false);
      const detailsButton = el("button", "schedule-detail-label routing-details-button", "");
      detailsButton.type = "button"; detailsButton.setAttribute("aria-label", UI_COPY.schedule.details);
      detailsButton.setAttribute("aria-expanded", "false"); detailsButton.appendChild(icon("chevron-right"));
      detailsButton.addEventListener("click", () => {
        detailsEl.open = !detailsEl.open;
        detailsButton.setAttribute("aria-expanded", String(detailsEl.open));
      });
      sourceRow.appendChild(detailsButton);
      routeCard.appendChild(sourceRow);
      const codes = (result.records || []).map((record) => record.train_code).filter(Boolean);
      const batch = el("button", "routing-batch", `${UI_COPY.routing.batchPrefix}${toChineseCount(codes.length)}${UI_COPY.routing.batchSuffix}`);
      batch.type = "button";
      batch.addEventListener("click", () => sendStructuredAction(
        { kind: "train_schedule_batch", trains: codes, date: result.focus_date || null },
          `查询 ${codes.length} 趟车的时刻表`,
      ));
      container.appendChild(routeCard);
      container.appendChild(detailsEl);
      container.appendChild(batch);
      container.appendChild(el("div", "routing-integrity-note", UI_COPY.routing.integrityNote));
      continue;
    }
    if (result.kind !== "train_schedule") continue;
    const card = el("section", "schedule-card");
    const head = el("div", "schedule-head");
    const titleWrap = el("div", "schedule-code-wrap");
    titleWrap.appendChild(el("strong", "schedule-code", result.train_code || "列车时刻"));
    appendTrainMetaBadges(titleWrap, result);
    head.appendChild(titleWrap);
    const scheduleLabel = String(result.schedule_type || "").includes("图定") ? result.schedule_type : "";
    head.appendChild(el("span", "schedule-example", scheduleLabel ? `${scheduleLabel}${result.sample_data ? ` · ${UI_COPY.schedule.sampleData}` : ""}` : ""));
    card.appendChild(head);
    if (result.requested_train_code && !(result.train_meta && result.train_meta.reform_alias)) {
      card.appendChild(el("div", "schedule-example", `原查询 ${result.requested_train_code} · 按 12306 对照转查`));
    }
    card.appendChild(el("div", "schedule-route",
      `${result.from_station || "—"} → ${result.to_station || "—"}`));
    const meta = el("div", "schedule-meta");
    if (result.date) { const date = el("span", ""); date.append(icon("calendar"), document.createTextNode(result.date.slice(5).replace("-", "月") + "日")); meta.appendChild(date); }
    if (result.duration) { const duration = el("span", ""); duration.append(icon("clock"), document.createTextNode(result.duration)); meta.appendChild(duration); }
    if (meta.childNodes.length) card.appendChild(meta);
    const table = document.createElement("table");
    const thead = document.createElement("thead");
    const header = document.createElement("tr");
    UI_COPY.schedule.columns.forEach((label) => header.appendChild(el("th", "", label)));
    thead.appendChild(header); table.appendChild(thead);
    const body = document.createElement("tbody");
    const stops = result.stops || [];
    for (const [stopIndex, stop] of stops.entries()) {
      const row = document.createElement("tr");
      row.className = "schedule-stop-row";
      const station = stop.station || stop.station_name || stop.name || "—";
      const stationCell = el("td", "schedule-station-cell");
      const line = el("span", "schedule-axis-line");
      line.classList.toggle("first", stopIndex === 0);
      line.classList.toggle("last", stopIndex === stops.length - 1);
      stationCell.appendChild(line);
      stationCell.appendChild(el("span", "schedule-axis-dot"));
      const stationText = el("div", "schedule-station-text");
      stationText.appendChild(el("strong", "schedule-station-name", station));
      if (stop.stopover_time) stationText.appendChild(el("span", "schedule-stopover", stop.stopover_time));
      stationCell.appendChild(stationText);
      row.appendChild(stationCell);
      row.appendChild(el("td", "", String(stop.arrive_time || "--")));
      row.appendChild(el("td", "", String(stop.start_time || "--")));
      body.appendChild(row);
    }
    table.appendChild(body);
    const axis = el("div", "schedule-table-wrap"); axis.appendChild(table); card.appendChild(axis);
    const note = el("div", "schedule-note"); note.append(icon("info"), document.createTextNode(UI_COPY.schedule.note)); card.appendChild(note);
    const sourceRow = el("div", "schedule-source");
    const sourceUrl = safeHttpSource((result.sources || [])[0]);
    if (sourceUrl) {
      const link = document.createElement("a"); link.href = sourceUrl; link.target = "_blank";
      link.rel = "noopener noreferrer"; link.append(icon("link"), document.createTextNode(`${displaySourceLabel(result)} · ${UI_COPY.schedule.source}`));
      sourceRow.appendChild(link);
    }
    const detailsEl = appendRequestDetails(result, requestMeta, false);
    const detailsButton = el("button", "schedule-detail-label", UI_COPY.schedule.details);
    detailsButton.type = "button";
    detailsButton.setAttribute("aria-expanded", "false");
    detailsButton.addEventListener("click", () => {
      detailsEl.open = !detailsEl.open;
      detailsButton.setAttribute("aria-expanded", String(detailsEl.open));
    });
    sourceRow.appendChild(detailsButton);
    card.appendChild(sourceRow);
    container.appendChild(card);
    container.appendChild(detailsEl);
  }
  return cursor;
}

const STATION_SCREEN_DEFAULT_LIMIT = 8;
const STATION_TIER_LABELS = {
  x: "X 动车",
  g: "G 高铁",
  tk: "T/K 动车",
  emu: "D/C/S",
  y: "Y 旅游",
  conv: "普速/其他",
};

function matchesStationDirection(row, dirFilter) {
  if (dirFilter === "all") return true;
  const dir = String(row.direction || "").trim().toLowerCase();
  if (dirFilter === "departure") {
    if (dir) {
      if (/depart|dep|through|始发|发车|出发|经停|过路/.test(dir)) return true;
      if (/arriv|arr|终到|到达/.test(dir)) return false;
    }
    return !!row.depart_time;
  }
  if (dirFilter === "arrival") {
    if (dir) {
      if (/arriv|arr|through|终到|到达|经停|过路/.test(dir)) return true;
      if (/depart|dep|始发|发车|出发/.test(dir)) return false;
    }
    return !!row.arrive_time;
  }
  return true;
}

function appendCardSources(card, sources) {
  if (!Array.isArray(sources) || !sources.length) return;
  const srcRow = el("div", "schedule-source");
  let linked = false;
  for (const raw of sources) {
    const safe = safeHttpSource(raw);
    if (safe) {
      let label = safe;
      try { label = new URL(safe).hostname.replace(/^www\./, ""); } catch { /* keep raw */ }
      const link = document.createElement("a");
      link.href = safe;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.append(icon("link"), document.createTextNode(label));
      srcRow.appendChild(link);
      linked = true;
    }
  }
  if (!linked) srcRow.appendChild(el("span", "", sources.join(" · ")));
  card.appendChild(srcRow);
}

function renderStationScreenCard(result) {
  const data = normalizeStationScreen(result) || {
    station: "", date: "", total: 0, rows: [], sources: [], note: "", error: "",
  };
  const card = el("section", "schedule-card station-screen-card");

  const head = el("div", "schedule-head");
  const titleWrap = el("div", "schedule-code-wrap");
  const titleText = data.station
    ? (data.station.includes("大屏") ? data.station : `${data.station} · 车站大屏`)
    : "车站大屏";
  titleWrap.appendChild(el("strong", "schedule-code", titleText));
  if (data.date) {
    const dateLabel = /^\d{4}-\d{2}-\d{2}$/.test(data.date)
      ? `${data.date.slice(5).replace("-", "月")}日` : data.date;
    titleWrap.appendChild(el("span", "station-screen-date", dateLabel));
  }
  head.appendChild(titleWrap);
  const countText = data.total > data.rows.length && data.rows.length > 0
    ? `展示 ${data.rows.length} / 共 ${data.total} 趟`
    : `共 ${data.total} 趟`;
  head.appendChild(el("span", "station-screen-count", countText));
  card.appendChild(head);

  let dirFilter = "all";
  let tierFilter = "all";
  let expanded = false;

  const presentTones = [];
  for (const row of data.rows) {
    const tone = tierBadgeTone(row.train_meta && row.train_meta.tier);
    if (!presentTones.includes(tone)) presentTones.push(tone);
  }

  const filtersWrap = el("div", "station-screen-filters");
  const dirGroup = el("div", "station-screen-chip-group");
  const dirButtons = [];
  for (const [value, label] of [["all", "全部"], ["departure", "出发"], ["arrival", "到达"]]) {
    const btn = el("button", `station-chip${value === dirFilter ? " active" : ""}`, label);
    btn.type = "button";
    btn.setAttribute("aria-pressed", String(value === dirFilter));
    btn.addEventListener("click", () => {
      dirFilter = value;
      expanded = false;
      for (const item of dirButtons) {
        const active = item.value === dirFilter;
        item.btn.classList.toggle("active", active);
        item.btn.setAttribute("aria-pressed", String(active));
      }
      renderRows();
    });
    dirButtons.push({ value, btn });
    dirGroup.appendChild(btn);
  }
  filtersWrap.appendChild(dirGroup);

  const tierButtons = [];
  if (presentTones.length > 1) {
    const tierGroup = el("div", "station-screen-chip-group");
    for (const [value, label] of [
      ["all", "全部车型"],
      ...presentTones.map((t) => [t, STATION_TIER_LABELS[t] || t.toUpperCase()]),
    ]) {
      const btn = el("button", `station-chip${value === tierFilter ? " active" : ""}`, label);
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(value === tierFilter));
      btn.addEventListener("click", () => {
        tierFilter = value;
        expanded = false;
        for (const item of tierButtons) {
          const active = item.value === tierFilter;
          item.btn.classList.toggle("active", active);
          item.btn.setAttribute("aria-pressed", String(active));
        }
        renderRows();
      });
      tierButtons.push({ value, btn });
      tierGroup.appendChild(btn);
    }
    filtersWrap.appendChild(tierGroup);
  }
  if (data.rows.length) card.appendChild(filtersWrap);

  const listEl = el("div", "station-screen-list");
  const toggleBtn = el("button", "station-screen-toggle", "");
  toggleBtn.type = "button";
  toggleBtn.hidden = true;
  toggleBtn.addEventListener("click", () => {
    expanded = !expanded;
    renderRows();
  });

  function renderRows() {
    listEl.replaceChildren();
    const filtered = data.rows.filter((row) => {
      if (!matchesStationDirection(row, dirFilter)) return false;
      if (tierFilter !== "all" && tierBadgeTone(row.train_meta && row.train_meta.tier) !== tierFilter) {
        return false;
      }
      return true;
    });
    if (!filtered.length) {
      listEl.appendChild(el("div", "schedule-note",
        data.rows.length ? "当前筛选条件下暂无匹配车次。" : "暂无到发车次记录。"));
      toggleBtn.hidden = true;
      return;
    }
    const visible = expanded ? filtered : filtered.slice(0, STATION_SCREEN_DEFAULT_LIMIT);
    for (const row of visible) {
      const rowEl = el("div", "station-screen-row");

      const trainCol = el("div", "station-screen-train");
      const codeBtn = el("button", "station-screen-code", row.train_code);
      codeBtn.type = "button";
      codeBtn.title = `查询 ${row.train_code} 的时刻表`;
      codeBtn.addEventListener("click", () => sendStructuredAction(
        { kind: "train_schedule_batch", trains: [row.train_code], date: data.date || null },
        `查询 ${row.train_code} 的时刻表`,
      ));
      trainCol.appendChild(codeBtn);
      const tone = tierBadgeTone(row.train_meta && row.train_meta.tier);
      const tierLabel = (row.train_meta && (row.train_meta.tier_label || row.train_meta.prefix)) || "";
      if (tierLabel) {
        trainCol.appendChild(el("span", `tier-badge tier-${tone}`, tierLabel));
      }
      if (row.status_text) {
        trainCol.appendChild(el("span", "station-screen-status", row.status_text));
      }

      const infoCol = el("div", "station-screen-info");
      let destText = "—";
      if (row.from_station && row.to_station) destText = `${row.from_station} → ${row.to_station}`;
      else if (row.to_station) destText = `开往 ${row.to_station}`;
      else if (row.from_station) destText = `始发 ${row.from_station}`;
      infoCol.appendChild(el("div", "station-screen-dest", destText));
      const metaParts = [];
      if (row.platform) {
        metaParts.push(/站台|检票/.test(row.platform) ? row.platform : `${row.platform}站台`);
      }
      if (row.waiting_room) metaParts.push(row.waiting_room);
      if (row.train_model) metaParts.push(row.train_model);
      if (row.bureau) metaParts.push(row.bureau);
      if (metaParts.length) {
        infoCol.appendChild(el("div", "station-screen-meta", metaParts.join(" · ")));
      }

      const timeCol = el("div", "station-screen-time");
      const primaryTime = dirFilter === "arrival"
        ? (row.arrive_time || row.depart_time || "--:--")
        : (row.depart_time || row.arrive_time || "--:--");
      timeCol.appendChild(el("strong", "station-screen-time-main", primaryTime));
      if (row.arrive_time && row.depart_time && row.arrive_time !== row.depart_time) {
        const subTime = dirFilter === "arrival" ? `发 ${row.depart_time}` : `到 ${row.arrive_time}`;
        timeCol.appendChild(el("span", "station-screen-time-sub", subTime));
      }

      rowEl.append(trainCol, infoCol, timeCol);
      listEl.appendChild(rowEl);
    }

    if (filtered.length > STATION_SCREEN_DEFAULT_LIMIT) {
      toggleBtn.hidden = false;
      toggleBtn.textContent = expanded
        ? `收起（仅显示前 ${STATION_SCREEN_DEFAULT_LIMIT} 趟）`
        : `展开全部 ${filtered.length} 趟`;
      toggleBtn.setAttribute("aria-expanded", String(expanded));
    } else {
      toggleBtn.hidden = true;
    }
  }

  renderRows();
  card.appendChild(listEl);
  card.appendChild(toggleBtn);
  if (data.error) card.appendChild(el("div", "error-box", data.error));
  if (data.note) card.appendChild(el("div", "schedule-note", data.note));
  appendCardSources(card, data.sources);
  return card;
}

function formatShortDate(raw) {
  const s = String(raw || "");
  return /^\d{4}-\d{2}-\d{2}$/.test(s) ? `${s.slice(5).replace("-", "月")}日` : s;
}

function formatDurationMin(minutes) {
  if (minutes == null || !Number.isFinite(minutes)) return "";
  const total = Math.max(0, Math.round(minutes));
  const h = Math.floor(total / 60);
  const m = total % 60;
  if (h && m) return `${h}小时${m}分`;
  if (h) return `${h}小时`;
  return `${m}分钟`;
}

function formatKmValue(km) {
  if (km == null || !Number.isFinite(km)) return "—";
  const rounded = Number.isInteger(km) ? km : Number(km.toFixed(1));
  return `${rounded.toLocaleString("zh-CN")} km`;
}

const RAILLOG_OP_LABELS = {
  create: "新增运转记录",
  update: "修改运转记录",
  delete: "删除运转记录",
  favorite_add: "新增收藏",
  favorite_update: "修改收藏",
  favorite_delete: "删除收藏",
};

const RAILLOG_FIELD_LABELS = [
  ["date", "日期"],
  ["train_code", "车次"],
  ["from_station", "出发站"],
  ["to_station", "到达站"],
  ["emu_no", "车组号"],
  ["emu_model", "车型"],
  ["mileage_km", "里程"],
  ["line", "线路"],
  ["kind", "收藏类型"],
  ["target", "目标"],
  ["label", "标签"],
  ["notes", "备注"],
];

function renderRailLogSummaryCard(result) {
  const data = normalizeRailLogSummary(result) || {
    collection: "entries", trip_count: 0, mileage_km: null, mileage_missing_count: 0,
    station_count: 0, emu_count: 0, observed_emu_models: [], groups: [], items: [],
    sources: [], note: "", error: "",
  };
  const card = el("section", "schedule-card raillog-card");

  const head = el("div", "schedule-head");
  const titleWrap = el("div", "schedule-code-wrap");
  const titleText = data.collection === "favorites" ? "运转本 · 收藏夹" : "运转本概览";
  titleWrap.appendChild(el("strong", "schedule-code", titleText));
  head.appendChild(titleWrap);
  head.appendChild(el("span", "station-screen-count", `共 ${data.trip_count} 条`));
  card.appendChild(head);

  if (data.collection !== "favorites") {
    const metrics = el("div", "raillog-metrics");
    const metricDefs = [
      ["运转次数", `${data.trip_count} 次`],
      ["累计里程", formatKmValue(data.mileage_km)],
      [data.emu_count > 0 && data.station_count === 0 ? "担当车组" : "打卡车站",
        data.emu_count > 0 && data.station_count === 0 ? `${data.emu_count} 组` : `${data.station_count} 站`],
    ];
    for (const [label, value] of metricDefs) {
      const box = el("div", "raillog-metric");
      box.appendChild(el("span", "raillog-metric-label", label));
      box.appendChild(el("strong", "raillog-metric-value", value));
      metrics.appendChild(box);
    }
    card.appendChild(metrics);
  }

  if (data.items.length) {
    const listEl = el("div", "raillog-list");
    for (const item of data.items.slice(0, 10)) {
      const row = el("div", "raillog-row");
      const main = el("div", "raillog-row-main");
      const top = el("div", "raillog-row-top");
      if (item.train_code) {
        const codeBtn = el("button", "station-screen-code", item.train_code);
        codeBtn.type = "button";
        codeBtn.title = `查询 ${item.train_code} 的时刻表`;
        codeBtn.addEventListener("click", () => sendStructuredAction(
          { kind: "train_schedule_batch", trains: [item.train_code], date: item.date || null },
          `查询 ${item.train_code} 的时刻表`,
        ));
        top.appendChild(codeBtn);
        const tone = tierBadgeTone(item.train_meta && item.train_meta.tier);
        const tierLabel = (item.train_meta && (item.train_meta.tier_label || item.train_meta.prefix)) || "";
        if (tierLabel) top.appendChild(el("span", `tier-badge tier-${tone}`, tierLabel));
      } else if (item.target || item.label) {
        top.appendChild(el("strong", "raillog-fav-title", item.label || item.target));
        if (item.kind) top.appendChild(el("span", "reform-pill", item.kind));
      }
      if (item.from_station || item.to_station) {
        top.appendChild(el("span", "raillog-route", `${item.from_station || "—"} → ${item.to_station || "—"}`));
      }
      main.appendChild(top);
      const subParts = [];
      if (item.emu_no) subParts.push(item.emu_no);
      else if (item.emu_model) subParts.push(item.emu_model);
      if (item.line) subParts.push(item.line);
      if (item.notes) subParts.push(item.notes);
      if (subParts.length) main.appendChild(el("div", "raillog-row-sub", subParts.join(" · ")));

      const side = el("div", "raillog-row-side");
      if (item.date) side.appendChild(el("span", "raillog-row-date", item.date));
      if (item.mileage_km != null) side.appendChild(el("span", "raillog-row-km", formatKmValue(item.mileage_km)));
      row.append(main, side);
      listEl.appendChild(row);
    }
    card.appendChild(listEl);
  } else if (data.groups.length) {
    const listEl = el("div", "raillog-list");
    for (const grp of data.groups) {
      const row = el("div", "raillog-row");
      const main = el("div", "raillog-row-main");
      main.appendChild(el("strong", "raillog-fav-title", grp.key));
      const side = el("div", "raillog-row-side");
      side.appendChild(el("span", "raillog-row-date", `${grp.trip_count} 次`));
      if (grp.mileage_km != null) side.appendChild(el("span", "raillog-row-km", formatKmValue(grp.mileage_km)));
      row.append(main, side);
      listEl.appendChild(row);
    }
    card.appendChild(listEl);
  } else if (!data.error) {
    card.appendChild(el("div", "schedule-note", "暂无运转记录。"));
  }

  if (data.mileage_missing_count > 0) {
    card.appendChild(el("div", "schedule-note", `其中 ${data.mileage_missing_count} 条记录缺少里程，统计仅包含已知里程。`));
  }
  if (data.error) card.appendChild(el("div", "error-box", data.error));
  if (data.note) card.appendChild(el("div", "schedule-note", data.note));
  appendCardSources(card, data.sources);
  return card;
}

function renderRailLogDraftCard(result) {
  const data = normalizeRailLogDraft(result) || {
    status: "pending_confirmation", draft_id: "", operation: "create", entry_id: "",
    fields: {}, train_meta: null, sources: [], note: "", error: "",
  };
  const card = el("section", "schedule-card raillog-card raillog-draft-card");

  const head = el("div", "schedule-head");
  const titleWrap = el("div", "schedule-code-wrap");
  titleWrap.appendChild(el("strong", "schedule-code", RAILLOG_OP_LABELS[data.operation] || "运转记录草稿"));
  if (data.train_meta) {
    const tone = tierBadgeTone(data.train_meta.tier);
    const tierLabel = data.train_meta.tier_label || data.train_meta.prefix;
    if (tierLabel) titleWrap.appendChild(el("span", `tier-badge tier-${tone}`, tierLabel));
  }
  head.appendChild(titleWrap);
  const alreadySaved = data.status === "saved" || data.status === "confirmed";
  const statusPill = el("span", "station-screen-count", alreadySaved ? "已记入" : "待确认");
  head.appendChild(statusPill);
  card.appendChild(head);

  const fieldsGrid = el("dl", "raillog-draft-fields");
  for (const [key, label] of RAILLOG_FIELD_LABELS) {
    if (data.fields[key] == null || data.fields[key] === "") continue;
    const item = el("div", "raillog-draft-field");
    item.appendChild(el("dt", "raillog-draft-key", label));
    const valText = key === "mileage_km" ? `${data.fields[key]} km` : String(data.fields[key]);
    item.appendChild(el("dd", "raillog-draft-val", valText));
    fieldsGrid.appendChild(item);
  }
  if (data.entry_id && data.operation.includes("delete")) {
    const item = el("div", "raillog-draft-field");
    item.appendChild(el("dt", "raillog-draft-key", "记录 ID"));
    item.appendChild(el("dd", "raillog-draft-val", data.entry_id));
    fieldsGrid.appendChild(item);
  }
  if (fieldsGrid.childElementCount) card.appendChild(fieldsGrid);

  const actions = el("div", "raillog-draft-actions");
  const confirmBtn = el("button", `raillog-confirm-btn${alreadySaved ? " confirmed" : ""}`,
    alreadySaved ? "已记入运转本" : "确认记入运转本");
  confirmBtn.type = "button";
  confirmBtn.disabled = alreadySaved;
  const feedback = el("div", "raillog-draft-feedback", "");
  feedback.hidden = true;

  confirmBtn.addEventListener("click", async () => {
    confirmBtn.disabled = true;
    confirmBtn.textContent = "正在保存…";
    feedback.hidden = true;
    try {
      const sessionId = state.convId || "default";
      const url = data.draft_id
        ? `${API_BASE}/api/raillog/drafts/${encodeURIComponent(data.draft_id)}/confirm`
        : `${API_BASE}/api/raillog`;
      const payload = data.draft_id
        ? { session_id: sessionId, confirmed: true, edits: {} }
        : { session_id: sessionId, operation: data.operation, entry_id: data.entry_id || null, fields: data.fields };
      const resp = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!resp.ok) {
        let msg = `保存失败（HTTP ${resp.status}）`;
        try {
          const errBody = await resp.json();
          if (errBody && errBody.detail) msg = String(errBody.detail);
        } catch { /* ignore */ }
        throw new Error(msg);
      }
      confirmBtn.textContent = "已记入运转本";
      confirmBtn.classList.add("confirmed");
      statusPill.textContent = "已记入";
      toast("已记入运转本");
    } catch (err) {
      confirmBtn.disabled = false;
      confirmBtn.textContent = "确认记入运转本";
      feedback.textContent = (err && err.message) || "保存失败，请稍后重试";
      feedback.hidden = false;
      toast(feedback.textContent);
    }
  });

  actions.appendChild(confirmBtn);
  card.appendChild(actions);
  card.appendChild(feedback);
  if (data.error) card.appendChild(el("div", "error-box", data.error));
  if (data.note) card.appendChild(el("div", "schedule-note", data.note));
  appendCardSources(card, data.sources);
  return card;
}

const SPOTTING_DEFAULT_LIMIT = 10;

function renderSpottingWindowCard(result) {
  const data = normalizeSpottingWindow(result) || {
    station: "", spot_name: "", date: "", start_time: "", end_time: "",
    items: [], spot_docs: [], coverage: {}, notes: [], sources: [], error: "",
  };
  const card = el("section", "schedule-card spotting-card");

  const head = el("div", "schedule-head");
  const titleWrap = el("div", "schedule-code-wrap");
  const titleLabel = data.station || data.spot_name || "拍车窗口";
  titleWrap.appendChild(el("strong", "schedule-code",
    titleLabel.includes("拍车") ? titleLabel : `${titleLabel} · 拍车窗口`));
  if (data.date) titleWrap.appendChild(el("span", "station-screen-date", formatShortDate(data.date)));
  if (data.start_time || data.end_time) {
    titleWrap.appendChild(el("span", "reform-pill", `${data.start_time || "--:--"} - ${data.end_time || "--:--"}`));
  }
  head.appendChild(titleWrap);
  head.appendChild(el("span", "station-screen-count", `共 ${data.items.length} 趟`));
  card.appendChild(head);

  let actionFilter = "all";
  let tierFilter = "all";
  let expanded = false;

  const presentTones = [];
  for (const item of data.items) {
    const tone = tierBadgeTone(item.train_meta && item.train_meta.tier);
    if (!presentTones.includes(tone)) presentTones.push(tone);
  }

  if (data.items.length) {
    const filtersWrap = el("div", "station-screen-filters");
    const actionGroup = el("div", "station-screen-chip-group");
    const actionBtns = [];
    for (const [value, label] of [["all", "全部"], ["departure", "出发"], ["arrival", "到达"]]) {
      const btn = el("button", `station-chip${value === actionFilter ? " active" : ""}`, label);
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(value === actionFilter));
      btn.addEventListener("click", () => {
        actionFilter = value;
        expanded = false;
        for (const entry of actionBtns) {
          const active = entry.value === actionFilter;
          entry.btn.classList.toggle("active", active);
          entry.btn.setAttribute("aria-pressed", String(active));
        }
        renderTimeline();
      });
      actionBtns.push({ value, btn });
      actionGroup.appendChild(btn);
    }
    filtersWrap.appendChild(actionGroup);

    if (presentTones.length > 1) {
      const tierGroup = el("div", "station-screen-chip-group");
      const tierBtns = [];
      for (const [value, label] of [
        ["all", "全部车型"],
        ...presentTones.map((t) => [t, STATION_TIER_LABELS[t] || t.toUpperCase()]),
      ]) {
        const btn = el("button", `station-chip${value === tierFilter ? " active" : ""}`, label);
        btn.type = "button";
        btn.setAttribute("aria-pressed", String(value === tierFilter));
        btn.addEventListener("click", () => {
          tierFilter = value;
          expanded = false;
          for (const entry of tierBtns) {
            const active = entry.value === tierFilter;
            entry.btn.classList.toggle("active", active);
            entry.btn.setAttribute("aria-pressed", String(active));
          }
          renderTimeline();
        });
        tierBtns.push({ value, btn });
        tierGroup.appendChild(btn);
      }
      filtersWrap.appendChild(tierGroup);
    }
    card.appendChild(filtersWrap);
  }

  const timelineEl = el("ol", "spotting-timeline");
  const toggleBtn = el("button", "station-screen-toggle", "");
  toggleBtn.type = "button";
  toggleBtn.hidden = true;
  toggleBtn.addEventListener("click", () => {
    expanded = !expanded;
    renderTimeline();
  });

  function renderTimeline() {
    timelineEl.replaceChildren();
    const filtered = data.items.filter((item) => {
      if (actionFilter !== "all" && item.station_time_kind && item.station_time_kind !== actionFilter) {
        return false;
      }
      if (tierFilter !== "all" && tierBadgeTone(item.train_meta && item.train_meta.tier) !== tierFilter) {
        return false;
      }
      return true;
    });
    if (!filtered.length) {
      const emptyLi = el("li", "spotting-empty");
      emptyLi.appendChild(el("div", "schedule-note",
        data.items.length ? "当前筛选条件下暂无过车记录。" : "该时段暂无参考过车记录。"));
      timelineEl.appendChild(emptyLi);
      toggleBtn.hidden = true;
      return;
    }
    const visible = expanded ? filtered : filtered.slice(0, SPOTTING_DEFAULT_LIMIT);
    visible.forEach((item, idx) => {
      const li = el("li", "spotting-row");

      const timeCol = el("div", "spotting-time");
      timeCol.appendChild(el("strong", "spotting-clock", item.station_time || "--:--"));
      if (item.station_time_kind) {
        timeCol.appendChild(el("span", "spotting-kind",
          item.station_time_kind === "arrival" ? "到" : "发"));
      }

      const axis = el("span", "route-node-axis");
      axis.setAttribute("aria-hidden", "true");
      const line = el("span", "route-node-line");
      if (idx === 0) line.classList.add("first");
      if (idx === visible.length - 1) line.classList.add("last");
      axis.append(line, el("span", "route-node-dot"));

      const body = el("div", "spotting-body");
      const top = el("div", "spotting-body-top");
      const codeBtn = el("button", "station-screen-code", item.train_code);
      codeBtn.type = "button";
      codeBtn.title = `查询 ${item.train_code} 的时刻表`;
      codeBtn.addEventListener("click", () => sendStructuredAction(
        { kind: "train_schedule_batch", trains: [item.train_code], date: item.date || data.date || null },
        `查询 ${item.train_code} 的时刻表`,
      ));
      top.appendChild(codeBtn);
      const tone = tierBadgeTone(item.train_meta && item.train_meta.tier);
      const tierLabel = (item.train_meta && (item.train_meta.tier_label || item.train_meta.prefix)) || "";
      if (tierLabel) top.appendChild(el("span", `tier-badge tier-${tone}`, tierLabel));
      if (item.emu_no) top.appendChild(el("span", "reform-pill", item.emu_no));
      else if (item.rolling_stock) top.appendChild(el("span", "reform-pill", item.rolling_stock));
      body.appendChild(top);

      const subParts = [];
      if (item.direction) subParts.push(item.direction);
      if (item.rolling_stock_own) subParts.push(item.rolling_stock_own);
      if (item.station && item.station !== data.station) subParts.push(item.station);
      if (subParts.length) body.appendChild(el("div", "spotting-sub", subParts.join(" · ")));

      li.append(timeCol, axis, body);
      timelineEl.appendChild(li);
    });

    if (filtered.length > SPOTTING_DEFAULT_LIMIT) {
      toggleBtn.hidden = false;
      toggleBtn.textContent = expanded
        ? `收起（仅显示前 ${SPOTTING_DEFAULT_LIMIT} 趟）`
        : `展开全部 ${filtered.length} 趟`;
      toggleBtn.setAttribute("aria-expanded", String(expanded));
    } else {
      toggleBtn.hidden = true;
    }
  }

  renderTimeline();
  card.appendChild(timelineEl);
  card.appendChild(toggleBtn);
  if (data.error) card.appendChild(el("div", "error-box", data.error));
  for (const note of data.notes) card.appendChild(el("div", "schedule-note", note));
  appendCardSources(card, data.sources);
  return card;
}

function renderMemoryCandidatesCard(result) {
  const data = (result && result.data) || result || {};
  const fields = data.fields || {};
  const card = el("section", "schedule-card memory-card");
  const head = el("div", "schedule-head");
  const opMap = { create: "新增记忆", update: "更新记忆", delete: "删除记忆", archive: "归档记忆" };
  head.appendChild(el("strong", "schedule-code", opMap[data.operation] || "记忆草稿"));
  const badge = el("span", "schedule-example", result.status === "saved" ? "已确认" : "待确认");
  head.appendChild(badge);
  card.appendChild(head);
  const bodyText = fields.text || (data.record_id ? `目标记录：${data.record_id}` : "");
  if (bodyText) card.appendChild(el("p", "schedule-note", bodyText));
  if (result.status !== "saved" && data.draft_id) {
    const actions = el("div", "schedule-actions");
    const btn = el("button", "btn primary", "确认保存");
    btn.type = "button";
    const statusLine = el("span", "schedule-note", "");
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "正在确认…";
      try {
        const resp = await fetch(API_BASE + "/api/memory/v2/drafts/" + encodeURIComponent(data.draft_id) + "/confirm", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            session_id: data.session_id || state.convId || "default",
            confirmed: true,
            edits: {},
          }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || `HTTP ${resp.status}`);
        }
        badge.textContent = "已确认";
        btn.textContent = "已记住";
        statusLine.textContent = "已写入本机个人记忆。";
      } catch (e) {
        btn.disabled = false;
        btn.textContent = "确认保存";
        statusLine.textContent = `确认失败：${e.message || e}`;
      }
    });
    actions.append(btn, statusLine);
    card.appendChild(actions);
  }
  return card;
}

function renderMemoryResultsCard(result) {
  const data = (result && result.data) || result || {};
  const records = Array.isArray(data.records) ? data.records : [];
  const reasons = data.matched_reasons || {};
  const card = el("section", "schedule-card memory-card");
  const head = el("div", "schedule-head");
  head.appendChild(el("strong", "schedule-code", "检索到的个人记忆"));
  head.appendChild(el("span", "schedule-example", `${records.length} 条`));
  card.appendChild(head);
  if (!records.length) {
    card.appendChild(el("p", "schedule-note", "未命中相关本机记忆。"));
  } else {
    records.forEach((rec) => {
      const row = el("div", "schedule-note");
      const why = Array.isArray(reasons[rec.id]) && reasons[rec.id].length ? `（${reasons[rec.id].join("、")}）` : "";
      row.textContent = `[${rec.kind || "note"}] ${rec.text || ""}${why}`;
      card.appendChild(row);
    });
  }
  return card;
}

function renderTransferPlanCard(result) {
  const data = normalizeTransferPlan(result) || {
    origin: "", destination: "", date: "", via_station: "",
    items: [], coverage: {}, notes: [], sources: [], error: "",
  };
  const card = el("section", "schedule-card transfer-card");

  const head = el("div", "schedule-head");
  const titleWrap = el("div", "schedule-code-wrap");
  const titleText = (data.origin || data.destination)
    ? `${data.origin || "—"} → ${data.destination || "—"}`
    : "联程方案";
  titleWrap.appendChild(el("strong", "schedule-code", titleText));
  if (data.date) titleWrap.appendChild(el("span", "station-screen-date", formatShortDate(data.date)));
  if (data.via_station) titleWrap.appendChild(el("span", "reform-pill", `经 ${data.via_station}`));
  head.appendChild(titleWrap);
  head.appendChild(el("span", "station-screen-count", `共 ${data.items.length} 套方案`));
  card.appendChild(head);

  if (data.items.length) {
    const plansEl = el("div", "transfer-plans");
    data.items.forEach((plan, planIdx) => {
      const planBox = el("div", "transfer-plan-item");

      const planHead = el("div", "transfer-plan-head");
      const labelText = plan.legs.length > 1 ? `方案 ${planIdx + 1} · 换乘` : `方案 ${planIdx + 1} · 直达`;
      planHead.appendChild(el("strong", "transfer-plan-label", labelText));
      const summaryWrap = el("div", "transfer-plan-summary");
      const totalDur = formatDurationMin(plan.total_duration_min);
      if (totalDur) summaryWrap.appendChild(el("span", "transfer-plan-dur", `总耗时 ${totalDur}`));
      if (plan.reference_total_price != null) {
        summaryWrap.appendChild(el("strong", "transfer-plan-price", `参考 ¥${plan.reference_total_price}`));
      }
      planHead.appendChild(summaryWrap);
      planBox.appendChild(planHead);

      plan.legs.forEach((leg, legIdx) => {
        const legEl = el("div", "transfer-leg");
        const legTop = el("div", "transfer-leg-top");
        const codeWrap = el("div", "schedule-code-wrap");
        const codeBtn = el("button", "station-screen-code", leg.train_code);
        codeBtn.type = "button";
        codeBtn.title = `查询 ${leg.train_code} 的时刻表`;
        codeBtn.addEventListener("click", () => sendStructuredAction(
          { kind: "train_schedule_batch", trains: [leg.train_code], date: leg.date || data.date || null },
          `查询 ${leg.train_code} 的时刻表`,
        ));
        codeWrap.appendChild(codeBtn);
        const tone = tierBadgeTone(leg.train_meta && leg.train_meta.tier);
        const tierLabel = (leg.train_meta && (leg.train_meta.tier_label || leg.train_meta.prefix)) || "";
        if (tierLabel) codeWrap.appendChild(el("span", `tier-badge tier-${tone}`, tierLabel));
        legTop.appendChild(codeWrap);
        if (leg.reference_price != null) {
          const priceLabel = leg.price_seat ? `${leg.price_seat} ¥${leg.reference_price}` : `¥${leg.reference_price}`;
          legTop.appendChild(el("span", "transfer-leg-price", priceLabel));
        }
        legEl.appendChild(legTop);

        const legRoute = el("div", "transfer-leg-route");
        const startText = `${leg.start_time || "--:--"} ${leg.from_station || "—"}`;
        const arriveSuffix = leg.arrival_day_offset > 0 ? ` (+${leg.arrival_day_offset}日)` : "";
        const endText = `${leg.arrive_time || "--:--"}${arriveSuffix} ${leg.to_station || "—"}`;
        legRoute.appendChild(el("span", "transfer-leg-od", `${startText} → ${endText}`));
        const legDur = formatDurationMin(leg.duration_min);
        if (legDur) legRoute.appendChild(el("span", "transfer-leg-dur", legDur));
        legEl.appendChild(legRoute);

        planBox.appendChild(legEl);

        if (legIdx === 0 && plan.transfer) {
          const tr = plan.transfer;
          const gap = el("div", `transfer-gap${tr.risk ? " is-risk" : ""}`);
          const gapParts = [];
          if (tr.cross_station && tr.arrival_station && tr.departure_station) {
            gapParts.push(`跨站换乘：${tr.arrival_station} → ${tr.departure_station}`);
          } else if (tr.arrival_station) {
            gapParts.push(`同站换乘：${tr.arrival_station}`);
          } else {
            gapParts.push("换乘");
          }
          if (tr.interval_min != null) gapParts.push(`间隔 ${formatDurationMin(tr.interval_min)}`);
          gap.appendChild(el("span", "transfer-gap-text", gapParts.join(" · ")));

          const pills = [...tr.warnings];
          if (!pills.length && tr.interval_min != null && tr.interval_min < 20) {
            pills.push("换乘偏紧");
          }
          if (!pills.length && tr.cross_station) {
            pills.push("跨站移动");
          }
          if (pills.length) {
            const pillWrap = el("div", "transfer-gap-pills");
            for (const warnText of pills) {
              pillWrap.appendChild(el("span", "transfer-gap-pill", `⚠ ${warnText}`));
            }
            gap.appendChild(pillWrap);
          }
          planBox.appendChild(gap);
        }
      });

      plansEl.appendChild(planBox);
    });
    card.appendChild(plansEl);
  } else if (!data.error) {
    card.appendChild(el("div", "schedule-note", "暂无符合条件的联程方案。"));
  }

  if (data.error) card.appendChild(el("div", "error-box", data.error));
  for (const note of data.notes) card.appendChild(el("div", "schedule-note", note));
  appendCardSources(card, data.sources);
  return card;
}

function appendRequestDetails(result, requestMeta, hideSummary = false) {
  const detailsEl = document.createElement("details"); detailsEl.className = "request-details";
  if (hideSummary) {
    const summary = el("summary", "visually-hidden", UI_COPY.schedule.details);
    detailsEl.appendChild(summary);
  } else {
    detailsEl.appendChild(el("summary", "", UI_COPY.schedule.details));
  }
  const body = el("div", "request-details-body");
  const sourceLabel = result.kind === "emu_routing" ? "rail.re · 交路记录" : `${displaySourceLabel(result)} · 列车时刻`;
  const sourceRow = el("div", "request-detail-row request-source-row");
  const sourceIcon = el("span", "request-source-icon"); sourceIcon.appendChild(icon("link"));
  sourceRow.append(sourceIcon, el("strong", "", sourceLabel));
  if (result.sample_data) sourceRow.appendChild(el("span", "request-sample-badge", UI_COPY.details.sample));
  body.appendChild(sourceRow);
  const addRow = (label, value) => {
    if (value == null || value === "") return;
    const row = el("div", "request-detail-row"); row.appendChild(el("span", "", label)); row.appendChild(el("strong", "", String(value))); body.appendChild(row);
  };
  const rawDate = result.date || result.focus_date;
  addRow(UI_COPY.details.date, rawDate ? String(rawDate).replace(/^(\d{4})-(\d{2})-(\d{2})$/, "$2月$3日") : rawDate);
  addRow(UI_COPY.details.timeBasis, result.schedule_type || result.time_semantics);
  if (requestMeta.latencyMs != null) addRow(UI_COPY.details.latency, `${(Number(requestMeta.latencyMs) / 1000).toFixed(1)} 秒`);
  if (requestMeta.usage?.total_tokens != null) addRow(UI_COPY.details.usage, `${Number(requestMeta.usage.total_tokens).toLocaleString()} Token`);
  const logs = requestMeta.processLogs || [];
  detailsEl.appendChild(body);
  if (logs.length) {
    const tech = document.createElement("details"); tech.className = "request-tech";
    tech.appendChild(el("summary", "", UI_COPY.details.technicalLog));
    const pre = el("pre", "", logs.join("\n")); tech.appendChild(pre); detailsEl.appendChild(tech);
  }
  return detailsEl;
}

function displaySourceLabel(result) {
  return (result.sources || []).some((url) => String(url).includes("github.com/wensimehrp"))
    ? "GTFS" : "12306";
}

function toChineseCount(number) {
  return ({ 1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "七", 8: "八", 9: "九", 10: "十" })[number]
    || String(number);
}

function followupQuestions(meta, legacyTable = false) {
  if (legacyTable) {
    return [
      { label: UI_COPY.reading.availability, text: "查一下这趟车的余票", icon: "search" },
      { label: UI_COPY.reading.changeDate, text: "换个日期查询这趟车的时刻", icon: "calendar" },
    ];
  }
  const label = String(meta.intent || "");
  if (label.includes("票价")) {
    return [{ label: "再查余票", text: "再查一下余票" }, { label: "查看时刻表", text: "再看一下这趟车的时刻表" }];
  }
  if (label.includes("交路") || label.includes("担当")) {
    return [{ label: "查看时刻表", text: "查看这些车次的时刻表" }, { label: "再查余票", text: "再查一下余票" }];
  }
  if (label.includes("时刻")) {
    return [{ label: "查票价", text: "查一下这趟车的票价" }, { label: "查担当车组", text: "查一下这趟车的担当车组" }];
  }
  return [];
}

function intentLabel(raw) {
  const value = String(raw || "");
  if (value === "file_tool") return "资料处理";
  if (value === "app_action") return "应用设置";
  const translated = value.match(/^[a-z_]+（(.+)）$/);
  return translated ? translated[1] : value;
}

function renderIntentLine(refs, meta) {
  refs.intent.textContent = intentLabel(meta.intent);
  if (meta.questionType && meta.questionType !== "realtime") {
    refs.intent.appendChild(el("span", "qtype " + meta.questionType,
      meta.questionType === "knowledge" ? "知识型" : "混合型"));
  }
}

function renderSources(container, sources) {
  container.replaceChildren();
  if (!Array.isArray(sources) || !sources.length) return;
  const wrap = el("div", "sources");
  wrap.appendChild(el("span", "sources-label", "数据来源"));
  sources.forEach((raw, index) => {
    let url;
    try { url = new URL(String(raw)); } catch { return; }
    if (url.protocol !== "https:" && url.protocol !== "http:") return;
    const link = el("a", null, url.hostname.replace(/^www\./, "") + (sources.length > 1 ? ` ${index + 1}` : ""));
    link.href = url.href;
    link.title = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    wrap.appendChild(link);
  });
  if (wrap.querySelector("a")) container.appendChild(wrap);
}

function formatStats(meta) {
  const u = meta.usage || {};
  const secs = ((meta.latencyMs != null ? meta.latencyMs : 0) / 1000).toFixed(1);
  const total = u.total_tokens || 0;
  // 输入/输出分开显示：只有总数时，用户没法判断"慢"是慢在读长上下文还是慢在生成。
  // 设备端这两个数字的差距非常悬殊（prefill ~26 tok/s vs decode ~15 tok/s，
  // 而且提示词动辄上千 token），少了分解就看不出瓶颈在哪。
  const split = (u.prompt_tokens || u.completion_tokens)
    ? `（输入 ${(u.prompt_tokens || 0).toLocaleString()} / 输出 ${(u.completion_tokens || 0).toLocaleString()}）`
    : "";
  return "本次用量：" + total.toLocaleString() + " Token" + split + " · 耗时 " + secs + " 秒";
}

function emptyState() {
  const d = el("div", "empty");
  const mark = el("div", "empty-mark");
  mark.appendChild(icon("train"));
  d.appendChild(mark);
  d.appendChild(el("h2", null, "想查哪趟列车？"));
  d.appendChild(el("p", null, "查询 12306 与 rail.re 数据，帮你看票价、时刻和车组。"));
  const quick = el("div", "quick-grid");
  for (const [iconName, label, question] of [
    ["ticket", "查票价", "明天北京南到上海虹桥的 G1 票价"],
    ["clock", "查时刻", "G1 今天的时刻表"],
    ["route", "查交路", "CR400BF-5033 今天的交路"],
    ["camera", "找机位", "我想找一个拍 CR400AF 的机位"],
  ]) {
    const b = el("button", "quick-item");
    b.type = "button";
    b.appendChild(icon(iconName, "quick-icon"));
    b.appendChild(el("span", "quick-label", label));
    b.addEventListener("click", () => { inputEl.value = question; autoGrow(); inputEl.focus(); });
    quick.appendChild(b);
  }
  d.appendChild(quick);
  d.appendChild(el("p", "empty-section", "试试这样问"));
  const examples = el("div", "empty-examples");
  for (const question of ["明天 G1 北京南到上海虹桥多少钱？", "G8932 今天会经过哪些站？"]) {
    const b = el("button", "ex", question);
    b.type = "button";
    b.addEventListener("click", () => { inputEl.value = question; autoGrow(); inputEl.focus(); });
    examples.appendChild(b);
  }
  d.appendChild(examples);
  d.appendChild(el("p", "empty-tip", "点选后可先编辑，再发送。结果会附数据来源。"));
  return d;
}

/** 重绘当前对话。 */
/** 在对话区插入一条可操作的错误提示（带「去配置」）。 */
function showChatError(message) {
  chatEl.innerHTML = "";
  const box = el("div", "chat-error");
  box.appendChild(el("span", null, "⚠️ " + message));
  const go = el("button", "btn primary", "去配置");
  go.addEventListener("click", () => navigate("#/settings"));
  box.appendChild(go);
  chatEl.appendChild(box);
  scrollBottom();
}

function renderChat(pendingReplyId = null) {
  state.autoFollow = true;
  state.pendingBottom = false;
  state.readingAnchor = null;
  const cue = document.getElementById("new-content-cue"); if (cue) cue.hidden = true;
  const conv = store.get(state.convId) || store.current();
  state.convId = conv.id;
  chatEl.innerHTML = "";
  refreshTotal();
  if (!conv.messages.length) {
    chatEl.appendChild(emptyState());
    updateCtxInfo([]);
    return;
  }
  conv.messages.forEach((m, i) => {
    if (pendingReplyId && m.id === pendingReplyId) return;
    if (m.role === "user") {
      chatEl.appendChild(renderUserRow(m, i));
    } else {
      const refs = renderAssistantRow(m, i);
      m._refs = refs;
      chatEl.appendChild(refs.row);
    }
  });
  updateCtxInfo(conv.messages);
  scrollBottom();
}

// ---------- 发送 / 流式 ----------
function setGenerating(on) {
  state.generating = on;
  sendBtn.classList.toggle("stop", on);
  const readingPaused = !state.autoFollow && !!chatEl.querySelector(".row.assistant.has-table-answer");
  const sendIcon = icon(on ? "stop" : readingPaused ? "up" : "send", "send-icon");
  sendBtn.replaceChildren(sendIcon);
  sendBtn.title = on ? "停止生成" : "发送";
  sendBtn.setAttribute("aria-label", on ? "停止生成" : "发送");
  inputEl.placeholder = UI_COPY.loading.followupPlaceholder;
}

function turnSaved(status, convId, editText = "") {
  if (status === "ok" || status === "trimmed") return true;
  if (status === "failed") {
    toast("对话保存失败，请检查本机存储后重试。", 3500);
    return false;
  }
  if (status === "deleted") agentFiles.delete(convId);
  // 原生端已改动历史。普通发送的原文还在输入栏，内联编辑框重绘前另存其中的文字。
  if (editText && inputEl.value.trim() !== editText) {
    inputEl.value = inputEl.value ? inputEl.value + "\n" + editText : editText;
    autoGrow();
  }
  state.convId = store.currentId;
  if (viewChat.classList.contains("active")) {
    history.replaceState(null, "", "#/c/" + state.convId);
    renderChat();
    renderConvList();
    updateHeaderTitle();
  }
  toast(status === "deleted" ? "原对话已删除，请确认当前对话后再发送。" : "对话已有更新，请查看最新内容后重试。", 3500);
  return false;
}

async function send(messageOverride = null, displayAction = null, edit = null) {
  if (state.generating) { stopGeneration(); return; }
  const text = String(messageOverride == null ? inputEl.value : messageOverride).trim();
  if (!text) return;

  if (!displayAction) {
    const theme = themeCommand(text);
    if (theme) {
      let answer, target;
      if (theme === "undo" && previousAgentTheme == null) answer = "没有可撤销的主题切换。";
      else {
        target = theme === "undo" ? previousAgentTheme : theme;
        answer = theme === "undo" ? "已撤销主题切换。" : `已切换为${{ dark: "深色", light: "浅色", auto: "跟随系统" }[target]}模式。`;
      }
      const conv = store.current();
      const turn = await store.beginTurn(conv.id, { text, ...edit, answer, meta: {} });
      if (!turnSaved(turn.status, conv.id, edit ? text : "")) return;
      retryMemoryInBackground();
      if (target) {
        previousAgentTheme = theme === "undo" ? null : store.theme();
        store.setTheme(target);
      }
      if (messageOverride == null) { inputEl.value = ""; autoGrow(); }
      renderChat(); updateHeaderTitle(); renderConvList(); return;
    }
    if (/^(请|帮我)?(导入|打开|选择|上传)(文件|图片)[。！!]?$/u.test(text)) {
      const convId = store.current().id;
      try {
        const file = await pickTextFile(text.includes("图片"));
        if (file) {
          agentFiles.set(convId, [file]);
          if (store.current().id === convId) {
            inputEl.value = /\.(png|jpe?g|webp|gif)$/i.test(file.name)
              ? "请阅读这张图片，提取主要信息" : "请阅读已导入的文档，提取主要信息";
            autoGrow();
          }
          toast("已导入 " + file.name + "，发送问题后处理；输入“移除附件”可清除。");
        }
      } catch (error) { toast(error.message); }
      return;
    }
    if (text === "移除附件") { agentFiles.delete(store.current().id); inputEl.value = ""; autoGrow(); toast("附件已移除"); return; }
  }

  // 用户主动关掉了引导条、却仍未配置任何 Key：不要在对话里默默失败，
  // 直接给一条可操作的错误（并保留「去配置」入口）。
  if (!displayAction && !agentFiles.has(store.current().id)) displayAction = newsCommand(text);
  if (displayAction?.kind !== "rail_news" && !llmConfigured()) {
    showChatError("尚未配置模型 API，无法生成回答。请先在「⚙️ 设置」里选择供应商并填入 API Key。");
    return;
  }

  await runAssistant(store.current().id, { text, ...edit, clearInput: messageOverride == null }, displayAction);
}

function sendStructuredAction(action, message) {
  return send(message, action);
}

/** 以同一次提交中的提问为准，history 取其之前的所有消息。 */
async function runAssistant(convId, options, displayAction = null) {
  if (state.generating || state.convId !== convId) return;
  // streaming 这个标记是"这条回答还没写完"的落盘证据：应用在生成途中被系统回收时，
  // 进程里涨到一半的正文会丢，本地留下的就是这个标记 + 已经落盘的那部分内容。
  // 下次打开据此如实提示"被打断了"，而不是让用户对着一个空气泡猜发生了什么。
  const assistant = { role: "assistant", content: "", meta: { streaming: true,
    ...(displayAction?.kind === "rail_news" && displayAction.refresh ? {newsRefresh: newsRefreshAction(displayAction)} : {}),
    ...(agentFiles.has(convId) && !displayAction ? {attachmentInput: true} : {}) } };
  const previousLength = store.get(convId)?.messages.length;
  const { status, replyId, memorySourceId } = await store.beginTurn(convId, { ...options, meta: assistant.meta });
  if (!turnSaved(status, convId, options.replaceIndex != null ? options.text : "")) return;
  if (options.clearInput) { inputEl.value = ""; autoGrow(); }
  const conv = store.get(convId);
  const aIndex = conv.messages.length - 1;
  const userIndex = aIndex - 1;
  const userText = conv.messages[userIndex].content;
  if (!displayAction && !agentFiles.has(convId)) displayAction = newsCommand(userText);
  const history = displayAction?.kind === "rail_news" ? [] : buildHistory(conv.messages, userIndex);
  if (options.replaceIndex != null || conv.messages.length !== previousLength + 2) {
    renderChat(replyId);
  } else {
    if (!previousLength) chatEl.innerHTML = "";
    chatEl.appendChild(renderUserRow(conv.messages[userIndex], userIndex));
  }
  updateCtxInfo(conv.messages);
  updateHeaderTitle();
  renderConvList();
  // 登记"这一条正在生成"。渲染时靠它区分"活着"与"上次被打断"——
  // 只看 meta.streaming 是不行的：生成开始时那条消息的标记本来就是 true，
  // 于是每生成一次都会立刻挂上"被系统中断"的提示（用户实测就是这个现象）。
  state.live = { convId, index: aIndex };
  const refs = renderAssistantRow(assistant, aIndex);
  assistant._refs = refs;
  chatEl.appendChild(refs.row);
  refs.progress.textContent = "正在准备…";
  refs.progress.hidden = true;
  refs.loadingCard.hidden = false;
  scrollBottom();

  setGenerating(true);
  const controller = new AbortController();
  state.controller = controller;

  const stageOrder = { intent: "意图分类", extract: "信息抽取", retrieve: "数据检索" };
  let answerRaw = "";
  let thinkRaw = "";
  let toolSteps = [];
  let liveCards = [];
  let finished = false;
  const retry = () => {
    if (state.convId === convId) regenerate(aIndex, replyId, displayAction);
  };
  let conflict;
  const persist = () => {
    if (conflict) return conflict;
    const result = store.updateMessage(convId, aIndex, { content: answerRaw, meta: assistant.meta, replyId });
    if (result === "deleted" || result === "changed") {
      conflict = result;
      controller.abort();
    }
    return result;
  };
  // 流式途中**定期落盘**。不这么做的话，进程在生成到一半时被系统回收（本应用刻意不用
  // 前台服务，切到后台久了就会被杀），那条回答在本地就是空的 —— 正文原先只在结束时写一次。
  // 节流到约 1.5 秒：每来一个 delta 就序列化整份状态没必要，代价也不小。
  let persistedAt = 0;
  const persistThrottled = () => {
    const now = Date.now();
    if (now - persistedAt < 1500) return;
    persistedAt = now;
    if (thinkRaw) assistant.meta = { ...assistant.meta, thinking: thinkRaw };
    persist();
  };

  // 流式正文渲染节流。原先每个 delta 都 `renderMarkdown(整篇) + innerHTML`：
  // 一次回答上百个 delta 就把整篇 Markdown 重新解析、整棵 DOM 重新排版上百次，
  // 长回答（逐站列表、表格）在移动 WebView 上表现为滚动卡顿、键盘跟随迟滞。
  // 现在 delta 只累加到字符串，渲染合并成"每帧最多一次、且间隔 ≥ 50 ms"，
  // 结束时的收尾渲染仍是一次完整渲染（见 finally）。
  function refreshReplyBlocks() {
    refs.answerStart = renderReplyBlocks(refs.structuredBox, assistant.meta, answerRaw);
    refs.ans.innerHTML = renderMarkdown(answerRaw.slice(refs.answerStart));
  }
  const renderAnswer = rafThrottle(() => {
    refs.ans.innerHTML = renderMarkdown(answerRaw.slice(refs.answerStart)) + '<span class="caret"></span>';
    if (!state.autoFollow) {
      restoreReadingAnchor();
      state.pendingBottom = true;
      const cue = document.getElementById("new-content-cue");
      if (cue) cue.hidden = false;
    } else scrollBottom();
  }, 50);

  try {
    if (!displayAction && (fileCommand(userText) || agentFiles.has(convId))) {
      retryMemoryInBackground();
      const fileStarted = performance.now();
      assistant.meta.intent = "file_tool";
      syncStructuredPresentation(refs, assistant.meta);
      refs.loadingCard.hidden = true;
      refs.progress.textContent = "正在读取资料…";
      refs.progress.hidden = false;
      refs.stats.hidden = true;
      const response = await fetch(API_BASE + "/api/agent/run", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal: controller.signal,
        body: JSON.stringify({ message: userText, history: fileHistory(conv.messages, userIndex), actions: ["files"],
          files: agentFiles.get(convId) || [], input_types: inputTypes(activeCloudEntry()), ...llmSpec() }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "文件处理失败");
      if (result.needs_local_ocr) throw new Error(result.answer || "本地 OCR 不可用，请安装识别组件后重试");
      if (!result.handled) throw new Error("未识别出文件操作");
      if (controller.signal.aborted) throw new DOMException("已取消", "AbortError");
      for (const file of result.files || []) downloadArtifact(file);
      agentFiles.delete(convId);
      answerRaw = result.answer || "处理完成。";
      assistant.content = answerRaw;
      assistant.meta = { ...assistant.meta, intent: "file_tool", usage: result.usage || {},
        inputProcessing: result.input_processing || [], latencyMs: Math.round(performance.now()-fileStarted) };
      delete assistant.meta.streaming;
      refs.progress.textContent = "";
      refs.loadingCard.hidden = true;
      refs.stats.textContent = formatStats(assistant.meta);
      renderIntentLine(refs, assistant.meta);
      syncStructuredPresentation(refs, assistant.meta);
      finished = true; renderAnswer();
      return;
    }
    const caps = clientCapabilities();
    const memoryMode = await memoryModeForTurn();
    if (controller.signal.aborted) throw new DOMException("已取消", "AbortError");
    const resp = await fetch(API_BASE + "/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: userText, history,
        session_id: convId,
        memory_mode: memoryMode,
        memory_source_id: memorySourceId,
        ...(caps.length ? { client_capabilities: caps } : {}),
        ...(displayAction ? { display_action: displayAction } : {}),
        // 供应商覆盖（BYOK）：未选择时为空对象，服务端用自身配置
        ...(displayAction?.kind === "rail_news" ? {} : llmSpec()),
      }),
      signal: controller.signal,
    });
    if (!resp.ok || !resp.body) {
      let detail = "";
      try {
        const j = await resp.json();
        const d = j && j.detail;
        if (d && typeof d === "object" && !Array.isArray(d)) detail = d.message || d.code || "";
        else if (Array.isArray(d) && d.length) {
          detail = String((d[0] && d[0].msg) || "").replace(/^Value error,\s*/, "");
        }
      } catch { /* 非 JSON 响应 */ }
      throw new Error(detail ? `请求失败（HTTP ${resp.status}）：${detail}` : `请求失败：${resp.status}`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";

    stream: for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf("\n\n")) >= 0) {
        const rawEvent = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        const line = rawEvent.split("\n").find((l) => l.startsWith("data: "));
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line.slice(6)); } catch { continue; }

        switch (ev.type) {
          case "stage": {
            const name = stageOrder[ev.stage] || ev.stage;
            refs.progress.textContent = "● 正在[" + name + "]…";
            if (ev.stage === "intent") {
              const railwayQuery = /schedule|emu_routing|列车时刻|车组交路/i.test(String(ev.msg || ""));
              refs.loadingCard.hidden = !railwayQuery;
              refs.progress.hidden = railwayQuery;
              refs.recognized = String(ev.recognized || "").trim();
              refs.loadingStage.textContent = refs.recognized
                ? `${UI_COPY.loading.recognized} ${refs.recognized} · ${UI_COPY.loading.stage}`
                : UI_COPY.loading.stage;
            } else if (ev.stage === "retrieve" && !refs.loadingCard.hidden) {
              const trace = String(ev.msg || "");
              const sourceText = trace.includes("emu.routing") ? "正在连接 rail.re"
                : trace.includes("train.schedule") ? "正在连接 12306" : UI_COPY.loading.stage;
              refs.loadingStage.textContent = refs.recognized
                ? `${UI_COPY.loading.recognized} ${refs.recognized} · ${sourceText}` : sourceText;
            }
            refs.logBody.appendChild(el("div", "log-line", "· [" + name + "] " + ev.ms + "ms"));
            if (ev.stage === "intent" && ev.msg) {
              const parts = String(ev.msg).split(" · ");
              assistant.meta = {
                ...assistant.meta,
                intent: parts[0],
                questionType: (parts[1] || "realtime").trim(),
              };
              renderIntentLine(refs, assistant.meta);
            }
            break;
          }
          case "tool_call": {
            const callId = ev.call_id || `tc_${toolSteps.length + 1}`;
            const step = {
              call_id: callId,
              tool: ev.tool || "",
              label: ev.label || ev.tool || "工具调用",
              status: "running",
              summary: ev.summary || "",
              duration_ms: null,
              sources: [],
            };
            const existingIdx = toolSteps.findIndex((s) => s.call_id === callId);
            if (existingIdx >= 0) toolSteps[existingIdx] = { ...toolSteps[existingIdx], ...step };
            else toolSteps.push(step);
            assistant.meta = { ...assistant.meta, toolSteps: [...toolSteps] };
            refs.agentTrace.dataset.programmatic = "true";
            renderAgentTrace(refs.agentTrace, toolSteps, true);
            delete refs.agentTrace.dataset.programmatic;
            refs.loadingCard.hidden = true;
            refs.progress.textContent = "";
            refs.progress.hidden = true;
            syncStructuredPresentation(refs, assistant.meta);
            scrollBottom();
            break;
          }
          case "tool_result": {
            const callId = ev.call_id || "";
            const idxStep = callId ? toolSteps.findIndex((s) => s.call_id === callId) : -1;
            const prev = idxStep >= 0 ? toolSteps[idxStep] : {};
            const updated = {
              call_id: callId || `tc_${toolSteps.length + 1}`,
              tool: ev.tool || prev.tool || "",
              label: ev.label || prev.label || ev.tool || "工具调用",
              status: ev.status || "ok",
              summary: ev.summary != null && ev.summary !== "" ? ev.summary : (prev.summary || ""),
              duration_ms: ev.duration_ms != null ? ev.duration_ms : (prev.duration_ms ?? null),
              sources: Array.isArray(ev.sources) ? ev.sources : (prev.sources || []),
            };
            if (idxStep >= 0) toolSteps[idxStep] = updated;
            else toolSteps.push(updated);
            assistant.meta = { ...assistant.meta, toolSteps: [...toolSteps] };
            refs.agentTrace.dataset.programmatic = "true";
            renderAgentTrace(refs.agentTrace, toolSteps, true);
            delete refs.agentTrace.dataset.programmatic;
            scrollBottom();
            break;
          }
          case "display_result": {
            const normalized = normalizeDisplayResults(ev.card ? [ev.card] : []);
            if (normalized.length) {
              liveCards = mergeDisplayCard(liveCards, normalized[0]);
              assistant.meta = { ...assistant.meta, displayResults: liveCards };
              refs.loadingCard.hidden = true;
              refreshReplyBlocks();
              syncStructuredPresentation(refs, assistant.meta);
              scrollBottom();
            }
            break;
          }
          case "memory_context": {
            const stale = !!ev.stale;
            assistant.meta = {
              ...assistant.meta,
              memoryContext: stale ? { ...ev, stale: true, refs: [] } : ev,
            };
            break;
          }
          case "assistant_profile": {
            if (ev.profile && typeof ev.profile === "object") {
              assistant.meta = { ...assistant.meta, assistant: ev.profile };
            }
            break;
          }
          case "assistant_personality": {
            if (ev.personality && typeof ev.personality === "object") {
              assistant.meta = { ...assistant.meta, personality: ev.personality };
            }
            break;
          }
          case "think":
          case "thinking":
            thinkRaw += ev.delta || "";
            refs.thinkPre.textContent = thinkRaw;
            if (thinkRaw) refs.thinkDetails.classList.remove("hidden");
            break;
          case "answer":
            answerRaw += ev.delta || "";
            assistant.content = answerRaw;
            renderAnswer();
            persistThrottled();
            break;
          case "replace":
            // 服务端在**生成中途**发现后文是连续重复（模型退化），把已吐出去的那段收回，
            // 整体替换成截断后的版本。没有这个事件，用户会看到一屏复读内容。
            answerRaw = ev.text || "";
            assistant.content = answerRaw;
            refreshReplyBlocks();
            renderAnswer();
            persistThrottled();
            break;
          case "billing":            // M11.3 起下发：先记录，暂不展示
            assistant.meta = { ...assistant.meta, billing: ev };
            break;
          case "done": {
            finished = true;
            refs.progress.textContent = "";
            refs.progress.hidden = false;
            refs.loadingCard.hidden = true;
            if (typeof ev.answer === "string") {
              answerRaw = ev.answer;
              assistant.content = answerRaw;
            }
            const finalSteps = Array.isArray(ev.tool_steps) && ev.tool_steps.length ? ev.tool_steps : toolSteps;
            const finalPolicy = ev.answer_policy || null;
            const finalQuestionType = ev.question_type
              || (finalPolicy === "knowledge" || finalPolicy === "mixed" ? finalPolicy : "realtime");
            const finalCards = Array.isArray(ev.display_results)
              ? normalizeDisplayResults(ev.display_results)
              : liveCards;
            assistant.meta = {
              ...assistant.meta,
              intent: ev.intent,
              questionType: finalQuestionType,
              answerPolicy: finalPolicy,
              toolSteps: finalSteps,
              usage: ev.usage || {},
              latencyMs: ev.latency_ms,
              thinking: ev.thinking || thinkRaw,
              sources: ev.sources || [],
              displayResults: finalCards,
              ...(ev.memory_context ? { memoryContext: ev.memory_context.stale ? { ...ev.memory_context, refs: [] } : ev.memory_context } : {}),
              ...(ev.assistant ? { assistant: ev.assistant } : {}),
              ...(ev.personality ? { personality: ev.personality } : {}),
              processLogs: ev.process_logs || [],
              // 模型是否因长度上限停止：必须在气泡里如实提示，
              // 否则用户会以为回答本来就写到这儿（真实反馈过）
              truncated: !!ev.truncated,
              truncateReason: ev.truncate_reason || null,
              ...(ev.error && !assistant.meta.error ? { error: sanitizeConnectionError(ev.error) } : {}),
            };
            refs.agentTrace.dataset.programmatic = "true";
            renderAgentTrace(refs.agentTrace, assistant.meta.toolSteps, false);
            delete refs.agentTrace.dataset.programmatic;
            refreshReplyBlocks();
            syncStructuredPresentation(refs, assistant.meta);
            renderIntentLine(refs, assistant.meta);
            refs.stats.textContent = formatStats(assistant.meta);
            if (assistant.meta.thinking) {
              refs.thinkPre.textContent = assistant.meta.thinking;
              refs.thinkDetails.classList.remove("hidden");
            }
            if (assistant.meta.processLogs.length) {
              refs.logBody.innerHTML = "";
              for (const l of assistant.meta.processLogs) {
                refs.logBody.appendChild(el("div", "log-line", "· " + l));
              }
            }
            refs.hintBox.replaceChildren();
            if (assistant.meta.questionType === "knowledge" || assistant.meta.questionType === "mixed") {
              refs.hintBox.appendChild(el("div", "knowledge-hint",
                "本题含知识型内容，部分信息可能未经过检索，请以官方资料为准。"));
            }
            if (assistant.meta.truncated) {
              // 按**原因**给不同指引：复读调大输出上限只会让它重复更久，方向是反的。
              refs.bubble.appendChild(el("div", "truncate-note",
                assistant.meta.truncateReason === "repetition"
                  ? "⚠️ 模型输出出现连续重复，已在重复开始处截断。请缩小问题范围后重试。"
                  : "⚠️ 回答因输出长度上限被截断（内容不完整）。可在「⚙️ 设置 → 编辑」里调大"
                    + "「最大输出」，或让问题更聚焦后重问。"));
            }
            renderSources(refs.sourcesBox, assistant.meta.sources);
            // A terminal snapshot completes the turn, even on a lingering connection.
            void reader.cancel().catch(() => {});
            break stream;
          }
          case "error":
            assistant.meta = { ...assistant.meta, error: sanitizeConnectionError(ev.message || "生成失败") };
            refs.progress.textContent = "";
            refs.progress.hidden = false;
            refs.loadingCard.hidden = true;
            if (!refs.errorBox) {
              refs.errorBox = buildConnectionError(assistant.meta.error, retry);
              refs.bubble.appendChild(refs.errorBox);
            }
            syncStructuredPresentation(refs, assistant.meta);
            break;
          default:
            break;
        }
      }
    }
    if (!finished) throw new Error("回复传输提前结束，已保留收到的内容，请重试。");
  } catch (e) {
    if (e && e.name === "AbortError") {
      assistant.meta = { ...assistant.meta, stopped: true };
      renderIntentLine(refs, assistant.meta);
      refs.ans.innerHTML = renderMarkdown(answerRaw.slice(refs.answerStart)) +
        (answerRaw ? "" : "<em>（未产生内容）</em>");
      refs.progress.textContent = "";
      refs.progress.hidden = false;
      refs.loadingCard.hidden = true;
      if (answerRaw) refs.bubble.appendChild(el("div", "stopped-tag", "⏹ 已停止生成（内容可能不完整）"));
      if (!conflict) toast("已停止生成");
    } else {
      assistant.meta = { ...assistant.meta, error: sanitizeConnectionError((e && e.message) || "网络/服务错误") };
      renderIntentLine(refs, assistant.meta);
      refs.progress.textContent = "";
      refs.progress.hidden = false;
      refs.loadingCard.hidden = true;
      refs.bubble.appendChild(buildConnectionError(assistant.meta.error, retry));
      syncStructuredPresentation(refs, assistant.meta);
    }
  } finally {
    // 先取消可能还挂着的节流渲染：否则它会在收尾渲染之后重画一次，
    // 把已经摘掉的 caret 又贴回去（表现为回答写完了光标还在闪）。
    renderAnswer.cancel();
    if (!finished && !assistant.meta.stopped && !assistant.meta.error) {
      assistant.meta = { ...assistant.meta, error: sanitizeConnectionError("连接中断，回答可能不完整") };
      refs.bubble.appendChild(buildConnectionError("连接中断，回答可能不完整", retry));
    }
    // 收尾做一次**完整**渲染（流式期间渲染是节流的，这里必须补上不带 caret 的最终版本）。
    // ⚠️ 判据是 `answerRaw`（有没有正文），**不能**是"DOM 里有没有 caret"：
    //    渲染被节流到下一帧，而一次很快的回答（mock / 命中缓存 / 短问短答）可能在第一帧
    //    之前就结束 —— 那时 caret 根本没来得及画出来，按 caret 判断就会**整段回答不显示**。
    //    实测踩过：模拟器 LLM_MOCK 下一次回答只剩意图与流程日志，正文空白（1.2ms 就流完了）。
    //    （caret 一旦存在就必然有正文，所以改判据不会放过"流到一半中断"的情况。）
    if (answerRaw) {
      refs.ans.innerHTML = renderMarkdown(answerRaw.slice(refs.answerStart));
    } else if (assistant.meta.stopped) {
      refs.ans.innerHTML = "<em>（未产生内容）</em>";
    }
    refs.loadingCard.hidden = true;
    state.controller = null;
    setGenerating(false);
    // 先摘掉"进行中"标记再落盘：万一正好死在这两步之间，下次会显示成"被打断"
    // —— 偏保守，但不会骗人。
    delete assistant.meta.streaming;
    state.live = null;             // 生成结束：这条不再是「活的」
    turnSaved(persist(), convId);
    refreshTotal();
    updateCtxInfo();
    updateHeaderTitle();
    renderConvList();
    restoreReadingAnchor();
    scrollBottom();
    // 完成后**不要**自动聚焦输入框：在手机上这会立刻弹出软键盘，把刚生成的回答
    // 顶走半屏（用户实测反馈）。桌面端有实体键盘，聚焦一下能接着打下一句，仍然保留。
    // 判据用 (hover: hover) 而不是"是不是 Android"：真正决定要不要弹键盘的是
    // 有没有指针设备，不是平台。
    if (!window.matchMedia || window.matchMedia("(hover: hover)").matches) inputEl.focus();
  }
}

function stopGeneration() { if (state.controller) state.controller.abort(); }

/**
 * 重算底部的「累计 Token」。
 *
 * **不是累加，是重算** —— 它等于当前对话里所有回答的 usage 之和。
 * 累加式的旧实现有两个消不掉的毛病：新开对话不归零；删消息/编辑重发后只增不减。
 * 重算天然自愈，所以凡是可能改变对话内容的地方（答完、切对话、删对话、编辑重发）
 * 都调它一次即可，不需要在各种分支里小心地"补加/回退"。
 */
function refreshTotal() {
  if (totalEl) totalEl.textContent = store.totalTokens().toLocaleString();
}

// ---------- 编辑 / 重新生成 ----------
function startEdit(index, row, msg) {
  if (state.generating) { toast("请先停止当前生成"); return; }
  const expected = store.get(state.convId)?.messages;
  if (expected?.[index] !== msg) { toast("对话已有更新，请重新选择消息。"); return; }
  row.classList.add("pinned");
  const original = msg.content;

  const wrap = el("div", "edit-wrap");
  const ta = document.createElement("textarea");
  ta.value = original;
  wrap.appendChild(ta);

  const acts = el("div", "edit-actions");
  const cancel = el("button", "btn", "取消");
  const ok = el("button", "btn primary", "发送");
  acts.appendChild(cancel);
  acts.appendChild(ok);
  wrap.appendChild(acts);

  const bubble = row.querySelector(".bubble");
  bubble.parentElement.replaceChild(wrap, bubble);
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);

  cancel.addEventListener("click", () => renderChat());
  ok.addEventListener("click", async () => {
    const newText = ta.value.trim();
    if (!newText) { toast("内容不能为空"); return; }
    if (newText === original) { renderChat(); return; }
    if (state.generating) { toast("请先停止当前生成"); return; }
    await send(newText, null, { replaceIndex: index, expected });
  });
}

async function regenerate(index, replyId = null, displayAction = null) {
  if (state.generating) { toast("请先停止当前生成"); return; }
  const conv = store.get(state.convId);
  const msg = conv && conv.messages[index];
  if (!msg || msg.role !== "assistant" || (replyId && msg.id !== replyId)) {
    toast("对话已有更新，请重新选择回复。");
    return;
  }
  if (msg.meta?.attachmentInput) {
    toast("这条回复使用了附件，请重新导入原附件后发送问题。", 3500);
    return;
  }
  let userIdx = index - 1;
  while (userIdx >= 0 && conv.messages[userIdx].role !== "user") userIdx--;
  if (userIdx < 0) { toast("找不到对应的提问"); return; }
  if (!displayAction && msg.meta?.newsRefresh?.kind === "rail_news") {
    displayAction = newsRefreshAction(msg.meta.newsRefresh);
  }
  await runAssistant(conv.id, { replaceIndex: userIdx, expected: conv.messages }, displayAction);
}

// ---------- 输入框 ----------
function autoGrow() {
  inputEl.style.height = "auto";
  inputEl.style.height = Math.min(inputEl.scrollHeight, Math.round(window.innerHeight * 0.36)) + "px";
}

// ---------- 事件绑定 ----------
sendBtn.addEventListener("click", () => send());
inputEl.addEventListener("input", autoGrow);
inputEl.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  if (e.isComposing || e.keyCode === 229) return;   // 中文输入法组合中
  if (e.shiftKey) return;
  e.preventDefault();
  if (state.generating) { toast("生成中，请先点击 ■ 停止"); return; }
  send();
});
menuBtn.addEventListener("click", () => {
  if (window.innerWidth < 768) {
    if (sidebarEl.classList.contains("open")) closeSidebar();
    else window.history.back();
    return;
  }
  sidebarEl.classList.contains("open") ? closeSidebar() : openSidebar();
});
scrimEl.addEventListener("click", closeSidebar);
document.getElementById("newchat").addEventListener("click", newConv);
// 侧栏原来的「ℹ️ 关于」按钮已移除（与顶栏「⚙️ 设置」入口重复），
// 关于内容并入设置页；对应的监听器也一并删除 —— 元素没了还去 addEventListener
// 会直接抛 TypeError，而它会把启动期的错误横幅整个点亮。
if (llmBtn) llmBtn.addEventListener("click", () => { navigate("#/settings"); });
if (historyBtn) historyBtn.addEventListener("click", () => navigate("#/history"));
if (newChatTopBtn) newChatTopBtn.addEventListener("click", newConv);
if (convSearchEl) convSearchEl.addEventListener("input", renderConvList);
chatEl.addEventListener("scroll", () => {
  if (chatEl.scrollHeight - chatEl.scrollTop - chatEl.clientHeight > 48) {
    state.autoFollow = false;
    rememberReadingAnchor();
    if (!state.generating && chatEl.querySelector(".row.assistant.has-table-answer")) sendBtn.querySelector(".send-icon").src = "assets/icons/up.svg";
  }
}, { passive: true });
const bottomCue = document.getElementById("new-content-cue");
if (bottomCue) bottomCue.replaceChildren(icon("down"), document.createTextNode(UI_COPY.reading.bottomCue));
if (bottomCue) bottomCue.addEventListener("click", () => {
  state.autoFollow = true; state.pendingBottom = false; state.readingAnchor = null; bottomCue.hidden = true;
  if (!state.generating) sendBtn.querySelector(".send-icon").src = "assets/icons/send.svg";
  scrollBottom(true);
});

// 桌面快捷键：Ctrl/Cmd+K 新对话，ESC 停止或收起侧栏
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (sidebarEl.classList.contains("open")) { closeSidebar(); return; }
    if (state.generating) stopGeneration();
  }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    newConv();
  }
});

// 离开页面/切后台前落盘（流式中途也能保住）
window.addEventListener("beforeunload", () => { store.save(); });
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") { store.save(); return; }
  renderLlmNotice();
});
// 视口变化：移动端旋转/宽度变化时收起抽屉
window.addEventListener("resize", () => {
  if (window.innerWidth >= 1024) closeSidebar();
  autoGrow();
});

// ---------- 初始化 ----------
store.load();
retryMemoryInBackground();
// 外观：应用存下来的模式，并在系统切换深浅色时实时跟随（默认模式是"跟随系统"）。
// 首屏那一下由 index.html 里的内联脚本负责（模块脚本是 defer 的，来不及防闪烁）。
store.initTheme();
// 版本是异步取的（Android 读 build.json、桌面读 /api/version）。
// 拿到后刷新角标；如果用户正停在设置/文档页，顺手重渲染一次把文字更新掉。
loadAppVersion().then(() => {
  if (verBadge) verBadge.textContent = versionLabel();
  if (/^#\/(settings|doc\/)/.test(location.hash)) handleRoute();
});
state.convId = store.currentId;
refreshTotal();
renderConvList();
updateHeaderTitle();
renderChat();
handleRoute();
autoGrow();
if (window.innerWidth >= 1024) inputEl.focus();
// 供应商列表、会话能力与顶栏徽标（异步，不阻塞首屏；失败时静默退回"服务端默认"）
void loadProviders();
void loadSessionCapabilities();
