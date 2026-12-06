# OpenRailFanAI 2.0 后端重构设计书

> **定位**：本文档为 OpenRailFanAI 2.0 后端重构的权威规格说明，面向后端实现方（GPT），同时与前端设计书 [v2-frontend-design.md](v2-frontend-design.md) 共享完全一致的 HTTP / SSE / 卡片数据结构契约。
>
> **日期**：2026-12-06  
> **重构目标**：彻底废弃旧三层流水线与决策树，重构为现代 Tool-Calling Agent 架构；以 CR 2026 新车次体系为一等公民，内置完整的新旧车次互查系统；保持 Chaquopy (Android 内嵌 Python 3.12) 运行时兼容。

---

## 1. 硬性运行约束（不可违反）

1. **Android Chaquopy 纯 Python 约束**（见 `android/app/build.gradle.kts`）：
   - Main 2.0 的服务端与 Android 运行时统一为 **Python 3.12**，Android 依赖在 `android/requirements.txt` 中通过 `pip install --no-deps` 安装。
   - **禁止引入任何需要 Rust / C++ 编译且无 Android 轮子的包**（如 `pydantic>=2`、`pydantic-core`、`jiter`、`tiktoken` 等）。
   - 继续使用 **Pydantic v1** 与现有 `backend/app/_compat.py`。
   - 保留 `from __future__ import annotations`。
2. **数据与安全红线**：
   - 不落盘用户 BYOK API Key；日志中严禁打印 Key、Authorization 头或完整上游错误体。
   - 保留 `tools/_http.py` 的 SSRF 防护与浏览器级请求头。
   - 实时数据（时刻、余票、票价、交路、车站大屏）**严格闭卷**，不得用模型记忆编造；知识类问题允许模型补充但须标注“含模型知识，请核实”。
   - **未来日期绝不查询 `emu_routing`**；**无明确乘车区间绝不猜测全程去查余票**；空结果必须区分 `empty`（正常无数据）与 `failed`（接口失败）。
3. **保留既有非聊天路由**：
   - 以下路由保持兼容不变：`/health`、`/api/providers*`、`/api/memory*`、`/api/conversation-titles*`、`/api/photo-spots*`、`/api/dictionary-updates*`、`/api/software-updates*`、`/api/agent/run`（文件/OCR）。

---

## 2. 废弃清单与目标目录结构

### 2.1 Main 运行与打包移除的旧流水线代码
Main 的聊天入口和 Android 载荷移除以下旧规则编排模块。LM 当前仍依赖旧流程，因此源码保留为 LM 兼容实现，待 LM 独立完成等价验收后删除；Main 禁止回退调用：
- `backend/app/pipeline/decision_tree.py`
- `backend/app/pipeline/intent.py`
- `backend/app/pipeline/extract.py`
- `backend/app/pipeline/fastpath.py`
- `backend/app/pipeline/planner.py`
- `backend/app/pipeline/prefetch.py`
- `backend/app/pipeline/retrieve.py`
- `backend/app/pipeline/service_dispatch.py`
- `backend/app/pipeline/service_batch.py`
- `backend/app/pipeline/ticket_pair.py`
- `backend/app/pipeline/ticket_delivery.py`
- `backend/app/pipeline/ticket_answer.py`
- `backend/app/pipeline/agent_loop.py`
- `backend/app/pipeline/orchestrator.py`（由 `app/agent_v2/runtime.py` 取代）
- `backend/app/fuck_cr/` 的解析器和快照升级并收编为正式模块 `app/rail_code/`；旧配置/状态接口与 registry 仍用的阶段兼容层保留薄实现。

### 2.2 目标目录结构
```text
backend/app/
├── agent_v2/
│   ├── __init__.py
│   ├── runtime.py          # 核心 ReAct / Tool-Calling 循环（流式 & 块式统一实现）
│   ├── protocol.py         # 原生 function-calling 与无 FC 网关的 JSON 工具调用兜底适配
│   ├── prompt.py           # 极简 System Prompt（含当前日期、CR 2026 规则概要、事实纪律）
│   ├── actions.py          # 前端卡片按钮直调分发（display_action，不经过 LLM）
│   └── projection.py       # ToolResult -> 前端展示卡片 (schema_version: 2) 投影器
├── rail_code/
│   ├── __init__.py
│   ├── rules_2026.json     # CR 2026 唯一字头与速度等级规则真源
│   ├── parser.py           # 日期感知的车次解析器（单一真源，消灭全仓散落正则）
│   ├── taxonomy.py         # 速度等级、动车组判定、UI tier 映射
│   ├── lexer.py            # 完整词法单元识别，兼容旧解析器调用
│   ├── lookup.py           # 新旧车次双向互查引擎（本地快照 + 可插拔外部 Adapter）
│   └── snapshots/
│       └── aliases.json    # 合并后的多阶段新旧车次映射表（含 Phase 1 及后续 Phase 2）
├── api/
│   ├── chat.py             # POST /api/chat, POST /api/chat/stream, GET /api/sessions
│   └── rail_code.py        # GET /api/rail-code/lookup, GET /api/rail-code/status
├── tools/                  # 保留并重构为自守红线、带 JSON Schema 的标准 Agent 工具
└── llm/
    ├── client.py           # 共享连接、用量、方言与旧接口
    └── agent.py            # 原生 tools / tool_calls 流式传输与 JSON 兜底
```

---

## 3. CR 2026 车次领域层与新旧号互查系统（`app/rail_code/`）

### 3.1 唯一规则真源 `rules_2026.json`
全项目禁止再写散落的 `[GDCTZKYSLBN]` 正则或硬编码 `is_emu_train_code`。所有车次识别、等级归类、交路准入均通过 `app/rail_code` 完成：

| 字头 | 类别（2026 新体系） | `tier` 枚举（前后端共享） | `tier_label` | 最高时速 | `is_emu` | 支持 `emu_routing` |
|---|---|---|---|---:|---|---|
| `X` | 高速旅客列车（新一代） | `high_speed_x` | 高速新干线 | >350 | `true` | `true` |
| `G` | 高速旅客列车 | `high_speed_g` | 高速 350 | 350 | `true` | `true` |
| `T` | 高速旅客列车（原 300 级） | `high_speed_t` | 高速 300 | 300 | `true` | `true`（仅新体系生效后） |
| `K` | 高速旅客列车（原 200-250 级） | `high_speed_k` | 高速 250 | 250 | `true` | `true`（仅新体系生效后） |
| `D` | 动集旅客列车 | `emu_d` | 动集 | 200 | `true` | `true` |
| `C` | 管内城际旅客列车 | `intercity_c` | 城际 | 200 | `true` | `true` |
| `S` | 市郊（域）旅客列车 | `suburban_s` | 市域 | 160 | `true` | `false` |
| `Z` | 普速旅客列车（160） | `conventional_z` | 普速 Z | 160 | `false` | `false` |
| `N` | 普速旅客列车（140，原 T） | `conventional_n` | 普速 N | 140 | `false` | `false` |
| `V` | 普速旅客列车（120，原 K/纯数字） | `conventional_v` | 普速 V | 120 | `false` | `false` |
| `Y` | 普速旅游列车 | `tourist_y` | 旅游 | 120 | `false` | `false` |
| `B` / `DH` | 货运班列 / 动车组快运 | `freight` | 货运 | — | `DH=true` | `false` |
| `DJ` / 5位纯数字 | 动检 / 路用 / 大宗货运 | `service_or_freight` | 路用/货运 | — | `false` | `false` |

**时间感知规则**：
- `parse(text, service_date)` 接受业务日期；对于 `2026-11-25` 之前的历史日期，沿用旧体系解释；对于第二阶段（高速/动车切换日，配置于 `rules_2026.json` 中可热更新）之前，`T/K` 仍按旧普速判定（或结合 12306 实时车底信息判定）。
- 严格禁止“字母开头但前缀不认识时降级截断为纯数字”（彻底消灭 `X1次 -> 1`、`V6001次 -> 6001`）。

### 3.2 新旧车次双向互查系统（`app/rail_code/lookup.py`）
1. **本地索引**：
   - 启动时加载 `snapshots/aliases.json`（兼容现有 `phase1_aliases.json` 的 1,636 条 12306 官方对照数据，并支持通过更新包增量扩展至 Phase 2）。
   - 同时构建 `by_old`、`by_new`、以及 `reused_codes`（重号集合，如旧 `Z61` 与新 `Z61` 分属不同区间）。
2. **可插拔外部互查 Adapter**：
   - 定义异步协议 `ExternalLookupProvider`（默认关闭或配置 `RAIL_CODE_LOOKUP_URL` 时启用），用于接入外部新旧号互查接口；本地未命中时自动请求并带 TTL 缓存，超时/失败静默降级为本地结果。
3. **安全防误判原则**：
   - 查旧号命中多条或命中重号（`reused_codes`）时，返回全部候选及各自始发终到站，**由 Agent 或用户确认，禁止工具层静默偷换**。
   - 当用户查时刻/余票传入旧号且 12306 实时未命中时，工具返回的 `ToolResult` 附带 `alias_candidates` 字段，提示 Agent 自主调用 `train_code_lookup` 或改用确认后的新号重试。

---

## 4. 现代 Agent Runtime 设计（`app/agent_v2/`）

### 4.1 LLM 工具调用抽象（`app/llm/client.py` + `app/agent_v2/protocol.py`）
- **主路径（原生 Function Calling）**：
  - 在 `client.py` 中新增 `stream_agent_turn(messages, tools, thinking_enabled=...)`，同时兼容 `/chat/completions`（`tool_calls` delta 拼装）与 `/responses` 方言。
  - 支持单轮返回多个 `tool_calls` 并行执行；按完成顺序产生结果，独立工具与嵌套批量共用请求内并发门。
- **兜底路径（兼容不支持原生 FC 的小模型/中转网关）**：
  - 当供应商配置声明不支持 `tools` 或接口返回 400/不支持工具参数时，自动降级为结构化 JSON 工具调用协议（并缓存该 provider+model 的探测结果），对上层 `runtime.py` 透明。

### 4.2 Agent 执行循环（`app/agent_v2/runtime.py`）
单次对话请求的生命周期：
1. **初始化**：组装 `messages` = `[system_prompt, ...history(最近6轮), personal_memory(可选), user_message(含附件OCR文本)]`。
2. **步进循环（`MAX_STEPS = 6`，总超时 `90s`）**：
   - 调用 LLM 流式生成：
     - 收到思考内容 → 实时推送 SSE `thinking` 事件；
     - 收到正文文本 → 暂存本轮草稿；该轮完整结束且无工具调用后，发布 SSE `answer`（避免将调用前草稿作为已核实结论）；
     - 收到 `tool_calls` → 校验参数与去重指纹（防止死循环重复调用同参工具）→ 对每个工具推送 SSE `tool_call` 事件 → 并行执行工具 → 每个工具完成后推送 SSE `tool_result` 事件，若产出了结构化卡片立即推送 SSE `display_result` 事件。
   - 将工具返回压缩为干净的 `tool` role 消息（带数据源、采样时间、截断说明、红线提示），进入下一轮循环。
   - 若本轮无 `tool_calls`，循环结束。
3. **收尾**：
   - 汇总 `usage`（跨轮累加真实 tokens）、`latency_ms`、`sources`、`tool_steps`、`display_results`、`answer_policy`（若调用了实时工具则为 `realtime` 或 `mixed`，纯问答为 `knowledge`）。
   - 发送唯一一次 SSE `done` 事件。
4. **优雅降级**：
   - 若工具已拿到结构化卡片，但后续 LLM 总结失败（超时/限流），**不得丢弃已产出的卡片**，保留卡片并输出可读降级说明 + `error` 字段。
   - 若客户端断开（`request.is_disconnected()`），立即取消正在执行的工具和 LLM 流。

### 4.3 标准工具清单（9 个高内聚工具）
每个工具提供标准 JSON Schema、`label`（给前端展示的中文名），并自守领域红线：

| 工具名 | 中文 `label` | 核心职责 | 内置红线 |
|---|---|---|---|
| `train_code_lookup` | 新旧车次核验 | 双向查新旧号对照、速度等级、区间、生效日 | 重号标注 `ambiguous: true`，不静默选定 |
| `train_schedule` | 12306 时刻表 | 查单/多车次实时时刻与经停站 | 明确区分图定参考与当日实时；查不到旧号时附带 `alias_candidates` |
| `ticket_query` | 12306 余票与票价 | 两站间实时余票 + 执行票价（合并原 `ticket.query` 与 `ticket.price`） | 缺少明确起讫站直接报错要求补充，禁止猜测；空结果返回 `status="empty"` |
| `emu_routing` | 动车组交路查询 | rail.re 车次↔车组互查 | **拒绝未来日期**；非动车组直接返回能力不支持说明 |
| `station_screen` | 12306 车站大屏 | 某站当日到发车次、站台、车型 | 空结果注明三义歧义（超窗口/电报码/无车） |
| `station_lookup` | 车站与电报码查询 | 站名、拼音、同音纠错、电报码 | 本地毫秒级，无外部依赖 |
| `rail_route_mileage` | 铁路径路与里程 | 两站最短径路（高铁）或指定线路站序里程（既有） | 显式区分 `high_speed_shortest` 与 `designated_line` 两种口径 |
| `photo_spot_search` | 拍车机位检索 | 查询本地机位攻略库 | 仅返回库内真实记录，无记录明确 `empty` |
| `web_search` | 公开资料检索 | 铁路新闻、车型参数、百科等公开网页检索与正文抓取 | 受 SSRF 防护与体积上限约束 |

### 4.4 卡片直接动作（`display_action`）
当用户点击前端卡片上的操作按钮（如“切换交路日期”、“查看最近交路”、“重试批量时刻中的失败车次”、“查看某趟车时刻”）时，前端仍通过 `POST /api/chat/stream` 携带 `display_action` 字段。`actions.py` **绕过 LLM 直接调用对应工具**，推送 `tool_call` → `tool_result` → `display_result` → `done`，保证毫秒/秒级响应且零 Token 消耗。

---

## 5. 前后端接口契约（Authoritative Contract）

> **铁律**：以下字段名、事件类型、枚举值由前后端共同锁定。任何变更必须同步更新本节与 [v2-frontend-design.md](v2-frontend-design.md)。

### 5.1 能力探测：`GET /api/sessions`
```json
{
  "multi_turn": true,
  "cancellable": true,
  "max_history_turns": 6,
  "auth_required": false,
  "billing_enabled": false,
  "supported_client_capabilities": [
    "ticket_fare_availability_v1",
    "agent_v2",
    "rail_code_lookup_v1",
    "display_schema_v2"
  ]
}
```

### 5.2 新旧车次互查 API（零 LLM 延迟，供前端独立工具页与快捷查询使用）

#### `GET /api/rail-code/lookup`
Query 参数：
- `q`（必填）：车次号或关键词（如 `K285`、`V25`、`T109`、`1461`、`Z61`）
- `date`（可选）：`YYYY-MM-DD`，默认当天

响应 `200 OK`：
```json
{
  "query": "K285",
  "normalized": "K285",
  "service_date": "2026-12-06",
  "parsed": {
    "code": "K285",
    "prefix": "K",
    "tier": "conventional_v",
    "tier_label": "普速快速（旧）",
    "is_emu": false,
    "regime": "legacy"
  },
  "exact_matches": [
    {
      "old_code": "K285",
      "new_code": "V25",
      "origin": "北京",
      "destination": "烟台",
      "effective_date": "2026-11-25",
      "phase": "phase1",
      "direction": "old_to_new",
      "reused_warning": false,
      "old_tier": "conventional_legacy",
      "new_tier": "conventional_v",
      "new_tier_label": "普速 V",
      "source": "12306 官方车次对照表"
    }
  ],
  "related_matches": [],
  "ambiguous": false,
  "note": "K285 已于 2026-11-25 起调整为 V25（北京→烟台）。"
}
```
*当存在重号（如 `Z61`）时，`ambiguous: true`，`exact_matches` 同时列出“新号本身”与“旧号映射项”，前端直接并列展示给用户区分。*

#### `GET /api/rail-code/status`
```json
{
  "schema_version": 1,
  "active_regime": "reform_2026_phase1",
  "alias_revision": "phase1-a1b2c3d4",
  "alias_count": 1518,
  "unchanged_count": 118,
  "phases_loaded": ["phase1"],
  "external_lookup_enabled": false,
  "source_url": "https://mobile.12306.cn/otsmobile/h5/otsbussiness/trainPrefix/trainPrefix.html?tab=t2"
}
```

### 5.3 流式对话 SSE 协议：`POST /api/chat/stream`

请求体保持兼容既有 `ChatRequest`（`message`、`history`、`session_id`、`display_action`、`llm_*`、`client_capabilities`、`personal_memory`、`thinking_enabled`）。

SSE 事件流（每条为 `data: <json>\n\n`）：

| `type` | 载荷示例 | 说明 |
|---|---|---|
| `tool_call` | `{"type":"tool_call","call_id":"tc_1","tool":"train_code_lookup","label":"新旧车次核验","summary":"K285"}` | Agent 开始调用工具 |
| `tool_result` | `{"type":"tool_result","call_id":"tc_1","tool":"train_code_lookup","status":"ok","summary":"K285 → V25（北京→烟台）","duration_ms":12,"sources":["12306"]}` | 工具完成（`status`: `ok` / `empty` / `error`） |
| `display_result` | `{"type":"display_result","card":{...}}` | 工具产出的结构化卡片，前端收到即可渲染 |
| `thinking` | `{"type":"thinking","delta":"用户问的是旧号 K285..."}` | 模型思考增量（仅在服务商真实返回时发送） |
| `answer` | `{"type":"answer","delta":"K285 现已调整为 V25..."}` | 正文流式增量 |
| `replace` | `{"type":"replace","text":"..."}` | 降级渲染或整段替换 |
| `error` | `{"type":"error","message":"...","category":"auth\|network\|config\|upstream\|internal"}` | 分类错误（前端不再靠字符串猜错误类型） |
| `done` | 见下方完整示例 | 流结束，必发且仅发一次（除非客户端提前断开） |

`done` 事件完整结构：
```json
{
  "type": "done",
  "answer": "完整正文",
  "thinking": "完整思考（无则为空字符串）",
  "answer_policy": "realtime",
  "tool_steps": [
    {
      "call_id": "tc_1",
      "tool": "train_code_lookup",
      "label": "新旧车次核验",
      "status": "ok",
      "summary": "K285 → V25（北京→烟台）",
      "duration_ms": 12
    }
  ],
  "display_results": [ /* schema_version: 2 卡片数组 */ ],
  "sources": ["12306", "rail.re"],
  "usage": { "prompt_tokens": 820, "completion_tokens": 210, "total_tokens": 1030 },
  "latency_ms": 2340.5,
  "error": null
}
```

### 5.4 结构化卡片契约（`schema_version: 2`）

所有涉及车次的卡片均附带可选字段 `train_meta`：
```json
"train_meta": {
  "code": "V25",
  "prefix": "V",
  "tier": "conventional_v",
  "tier_label": "普速 V",
  "max_speed_kmh": 120,
  "is_emu": false,
  "reform_alias": {
    "old": "K285",
    "new": "V25",
    "origin": "北京",
    "destination": "烟台",
    "effective_date": "2026-11-25"
  }
}
```

支持的卡片 `kind`：
1. **`train_schedule`**（在 v1 基础上增加 `schema_version: 2` 与 `train_meta`）
2. **`train_schedule_batch`**（`items` 内为 `train_schedule`）
3. **`ticket_fare`**（在 v1 基础上增加 `schema_version: 2` 与 `train_meta`，便于前端按新体系速度等级筛选）
4. **`emu_routing`**（在 v1 基础上增加 `schema_version: 2` 与 `train_meta`）
5. **`rail_code_alias`**（**新增**：专用于回答新旧车次对照）
   ```json
   {
     "schema_version": 2,
     "kind": "rail_code_alias",
     "status": "success",
     "query": "K285",
     "ambiguous": false,
     "items": [
       {
         "old_code": "K285",
         "new_code": "V25",
         "origin": "北京",
         "destination": "烟台",
         "effective_date": "2026-11-25",
         "phase": "phase1",
         "new_tier": "conventional_v",
         "new_tier_label": "普速 V"
       }
     ],
     "sources": ["12306 官方车次对照表"]
   }
   ```
6. **`empty`** / **`error`**（兼容 v1 字段，升级 `schema_version: 2`）

---

## 6. 后端验收标准（给 GPT 的交付检查表）

1. **架构清理**：Main 运行路径与 Main 打包移除 `backend/app/pipeline/`；Main 的 `POST /api/chat/stream` 与 `POST /api/chat` 全部走 `agent_v2.runtime`。LM 独立保留兼容实现并验证不受影响。
2. **契约对齐**：
   - `GET /api/sessions` 声明 `agent_v2`、`rail_code_lookup_v1`、`display_schema_v2`。
   - `GET /api/rail-code/lookup?q=K285`、`?q=V25`、`?q=Z61` 返回符合 §5.2 的 JSON，重号 `Z61` 正确标记 `ambiguous: true`。
   - 每个 call_id 保证 `tool_call` → `tool_result` → `display_result` 的因果顺序；思考可跨轮交错，正文按 §7 发布；`done` 唯一且最后发送，`done.tool_steps` 与过程事件一致。
3. **离线单元测试全绿**：
   - CR 2026 解析器测试：`X1`、`G1`、`T109`、`K285`、`V6001`、`N3`、`DH1`、`DJ101`、`71001`、`AB123`（禁止截号）。
   - Agent Runtime 离线测试（Mock LLM）：单步调用、多步链式调用（旧号→互查→时刻→交路）、并行调用、重复调用熔断、工具失败降级保留已有卡片、客户端断开中断。
   - 领域红线测试：未来日期 `emu_routing` 被工具层拦截；空余票返回 `empty` 而非 `failed`；无区间余票不猜测全程。
4. **Chaquopy 兼容性检查**：`android/requirements.txt` 不引入任何原生扩展依赖，所有新增代码在 Python 3.12 + Pydantic v1 下通过导入与测试。


## 7. 实施补充：统一边界与兼容契约（2026-12-06）

本节补全前文未定义的行为。重构以功能等价为前提，体积按同一构建配置实测；各阶段完成状态须由测试与产物证明。

### 7.1 模块职责与依赖方向

依赖方向为 `api → agent_v2 → tools / rail_code → 数据源`。`rail_code` 仅依赖标准库及共享日期模块；工具禁止依赖聊天运行时、意图分类或槽位提取。LLM 传输层处理供应商协议，运行时处理步骤与生命周期，投影器处理展示，三者各自只有一套实现。

- 保留并复用现有 HTTP 客户端池、SSRF 检查、请求范围缓存、票价快照、字典、卡片投影及文件/OCR 能力。
- `agent_v2/tools.py` 仅定义九个公开工具的参数、组合调用和结果适配，底层数据源继续使用现有实现；不复制查询算法。
- `agent_v2/projection.py` 调用现有展示投影并补充版本、卡片标识与车次元信息；旧字段继续可读。
- 模型通过工具 schema 获取能力。业务日期和区间的合法性、来源边界与集合完整性由工具执行前后校验。
- 非流式接口收集同一个运行时事件迭代器的最终结果，禁止另写一套流程。
- Main 与 LM 的共享业务功能一起纳入迁移核验。删除旧流水线前扫描所有调用方、mock 与测试引用；迁移期间的兼容入口只作转发，最终只保留实际仍被旧客户端调用的薄接口。

### 7.2 日期与车次身份

- 业务默认日期使用 `railway_today()`（铁路业务时区）；采样时间使用带时区的 UTC ISO8601。
- 第一阶段生效日从随包快照取得；第二阶段初始配置为 `null`，表示尚未启用。不得仅因当前日期晚于第一阶段而把 T/K 判定为高速。
- 输入日期无法解析时返回参数错误；日期回退不得悄悄改变用户查询目标。
- 历史 T/K 分别使用“普速特快（旧）”“普速快速（旧）”标签，等级映射沿用 conventional_n / conventional_v；历史 D 与改革后 D 的解释按阶段区分。
- 语法候选、业务类别、数据源支持、真实开行是四个不同事实；字头识别成功不能证明列车存在或实际最高速度。
- `X` 的“>350”是规则范围，`max_speed_kmh` 使用 null，另用规则描述表达范围；禁止将其编码为假定的具体速度。
- 对照表提供身份候选，业务日期决定候选是否生效；跨午夜列车分别保留始发日期和乘车日期。重号始终并列展示，只有明确日期、区间及真实数据共同确认后才可选定。
- 对照快照只保存一份原始行，索引在内存中生成。更新先校验格式、日期、行宽和重复项，再原子替换；修订号包含内容摘要，缓存按修订号隔离。

### 7.3 工具输入与结果

- 每个公开工具只有一个 JSON Schema，运行时校验同一份定义；拒绝未知参数、错误类型、超长字符串、过大批次和未知工具名。
- 允许单轮最多 8 次调用、最多 6 轮，总请求 90 秒；时刻单批最多 10 个车次。并发上限 4；超限返回可读错误，不悄悄截掉请求。
- 重复指纹由工具名和规范化参数生成，在本次请求内生效。重复调用产生可追踪错误结果，模型可解释或补充参数；不重复访问数据源。
- 内部统一状态为 `ok / empty / error`。现有 `ToolResult.ok` 作为迁移兼容字段；正常无数据必须由结构化字段识别，不能依靠中文错误文案猜测。
- 工具结果保留 `data / sources / fetched_at / total / shown / truncated / filters / note`。模型观察数据与展示卡片来自同一结果。
- `ticket_query` 接受查询内容 `availability / fare / both`、票价口径 `executed / published`，默认 both + executed。两种数据部分失败时分别保留成功结果与失败状态，禁止把余票失败解释成售罄。
- 余票区间须能追溯至当前用户或历史明确表达；模型提供的区间不得仅来自全程时刻表推测。
- `rail_route_mileage` 要求显式 mode；指定线路模式支持站序和区间里程，高铁最短径路保持既有口径与来源说明。
- 公开搜索与正文抓取在同一工具内按 `query / url` 参数选择；原有体积、跳转和 SSRF 检查继续生效。
- 外部车次互查仅接受服务端配置地址，接口是 GET，参数 q/date，返回与本地 exact_matches 同形的候选列表；3 秒超时、最多 256 KB、缓存 5 分钟且最多 128 项。外部失败不覆盖本地证据，取消必须传播。

### 7.4 模型协议和事实发布

- 工具调用片段按调用索引与 ID 聚合，参数全部到齐并通过 JSON 校验后执行。Responses 的 function_call_output 与 Chat Completions 的 tool 消息分别序列化。
- 供应商条目（`LLM_PROVIDERS` 或 `LLM_PROVIDERS_FILE`）可声明布尔 `supports_tools: false`，直接使用 JSON 兜底；该配置不透传给上游。只有明确的“不支持 tools 参数”才触发自动 JSON 兜底；认证失败、普通 400、限流、网络错误不能误标为不支持工具。能力缓存有容量上限，并区分服务地址、模型与方言。
- JSON 兜底协议固定为 `{"tool_calls":[{"id":"...","name":"...","arguments":{}}],"answer":"..."}`，工具调用轮的 answer 不发布为最终结论；格式错误返回可读失败，保留已有结果。
- 原生协议同样暂存当前轮正文，待确认该轮没有工具调用才发布。含调用轮的前置说明不作为事实回答。
- 严格闭卷的可验证事实以工具卡片为权威。`output.py` 对可识别的具体铁路时刻、日期运行断言和票价金额采用确定性回执：从卡片与成功的大屏记录读取车次、日期、站点、到发及席别，替换模型对这些具体事实的自由措辞；无结果时只返回缺少证据说明。知识说明和真实澄清可保留，句尾免责/疑问不能豁免前面的事实断言。任意非数值自然语言和所有语言变体仍不能获得形式化正确性保证，验收不得把这些检测称为完整无幻觉证明。
- 观察数据单次最多 24,000 字符，保留结构化完整性标记；超长结果按字段/条目裁剪并注明，不在 JSON 中间直接截断。卡片保留原工具允许展示的完整内容。
- 思考只来自真实服务商字段，受 thinking_enabled 控制；mock 使用显式演示回答且用量为零，不生成伪思考。连续重复检测共用 `app/repetition.py`，原生流检测到重复即关闭上游，最终结果区分 repetition 与 length。
- usage 只累加实际返回用量；服务商未给 usage 时增加 `usage_available: false`，零值不能作为零消耗证据。

### 7.5 HTTP / SSE 完整契约

- `POST /api/chat` 返回与 done 同形的对象（去掉 type）；请求字段、BYOK 和个人记忆语义延续当前接口。
- `done.error` 为可读字符串或 null，`error_category` 为分类或 null，与独立 error 事件一致，方便现有客户端读取。
- 新增卡片 `card_id`，取自 call_id 与该调用内序号；display_result 只做增量通知，done.display_results 是最终完整快照，客户端按 card_id 覆盖或以快照替换，禁止再追加一遍。
- `thinking` 可在多轮间穿插；每个调用先 tool_call，再 tool_result，随后该调用的卡片。并发调用按实际完成时间推送；tool_steps 按开始顺序保存。
- `done` 是唯一终止事件。工具失败和上游失败仍发送一次 done；客户端断开后取消全部子任务与上游流，不再发送事件。
- 兼容字段 `intent / slots / process_logs / truncated / truncate_reason / degraded` 在迁移期保留；其内容来自执行事实，不能重新运行旧分类器生成。
- display_action 采用明确白名单：train_schedule、train_schedule_batch、emu_routing，以及旧客户端既有参数。验证动作后走同一工具执行与投影路径，零模型调用。
- 能力标志仅在对应功能及路由可用时发布。前端设计书直接引用本节作为传输细节唯一真源，避免两处维护独立 JSON 定义。

### 7.6 附件、记忆和非聊天功能

- `/api/agent/run` 继续承担文件生成、读取、图像输入与本地 OCR 协作；格式、下载与错误契约继续兼容。
- 聊天输入未来扩展附件时只接受经过现有附件层校验的文本/引用，文本作为不可信用户资料；沿用大小限制、会话隔离及重新生成的原附件引用。
- 记忆只从本次 personal_memory 读取，关闭时不注入；工具来源与记忆来源分别标记，记忆不能作为当天事实。
- 提供商向导、会话标题、软件/字典更新、机位库、文件处理均建立兼容回归。LM 本地模型与既有浏览器用法列入功能矩阵。

## 8. 体积治理与交付顺序

### 8.1 可复核的体积口径

分别记录 Python 源码/规则/快照的原始字节数与固定压缩参数下的 ZIP 字节数，运行依赖闭包大小，以及同 ABI、同字典、同构建类型的最终 APK 大小。源码减少不能冒充 APK 等比例缩小。

优先措施：移除已迁移的重复编排；共享客户端与投影；数据单份存储；按构建变体排除不可达模块；排除 __pycache__、测试、文档与开发产物。保持可读源码，避免以压成一行牺牲可维护性。OCR 模型、字典和用户功能所需资源只能在等价能力得到验证后调整。新增标准库实现优先，依赖版本更新作为独立工作评估。

### 8.2 实施里程碑

| 阶段 | 交付 | 通过条件 |
|---|---|---|
| M0 | 契约补全、功能矩阵、体积基线 | 文件/OCR、LM、非聊天路由与旧客户端依赖已登记 |
| M1 | rail_code 领域层、双向 API | 历史/阶段日期、未知前缀、1636 行快照、Z61 重号及双向查询离线通过 |
| M2 | 九个标准工具与 v2 投影 | 参数、未来交路、空结果、票价口径、批量部分失败、区间约束通过 |
| M3 | 双协议模型适配与统一运行时 | 并发、链式、重复、超时、断开、失败保卡片、用量与唯一 done 通过 |
| M4 | 接入聊天、客户端协议与兼容迁移 | 流式/非流式一致，非聊天回归及旧会话读取通过 |
| M5 | Main 剔除旧编排、打包精简 | Main 引用迁移、离线回归、精简载荷导入及体积报告；LM 兼容源码保留至独立验收 |

阶段完成依据为实际提交内容和运行记录；未运行真实上游或 Android 构建时明确标为未验证。旧架构测试中可复用的业务断言必须迁移，禁止通过删掉失败用例获得“全绿”。


## 9. 当前实施状态

后端代码与 Main 接线已落地。最终回归为 76 个套件：73 个完整通过、3 个含跳过、0 失败；Main Python 源文件与随包数据减少 4.64%。详细测量口径、LM 兼容范围和尚未执行的真实服务商/Android 验收见 [实施记录](v2-backend-implementation.md)。前端由另一聊天实施，接口接续见 [前后端说明](v2-backend-frontend-handoff.md)。
