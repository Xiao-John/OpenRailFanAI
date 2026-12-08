# 本机个人记忆 v2 接口

管理路径为 `/api/memory/v2`，全部接口要求客户端连接来自 loopback，浏览器 Origin 与请求地址同源。SQLite 工作在线程中执行。请求未知字段拒绝，JSON 布尔字段只接受 `true/false`。参数错误 422、对象不存在或草稿不属于当前会话 404、修订冲突 409。

## 数据与版本

存储协议 `schema_version:3` 与展示卡片的 `schema_version:2` 分别版本化。库默认关闭。`revision` 是库变更版本；每条记录另有自己的 `revision`，用于编辑冲突检测。版本 1/2 的数据库在事务内迁移，保留已有开关、修订、记忆和待确认草稿。

记忆字段如下；新增至少提供 `text`，其余默认值由存储层补齐。

| 字段 | 类型与含义 |
|---|---|
| `kind` | `preference/profile/plan/note` |
| `text` | 1–2100 字符 |
| `tags` | 最多 16 个字符串，每个 1–40 字符 |
| `source` | 最多 100 字符，默认 `user` |
| `scope` | `global/session` |
| `session_id` | 会话范围记录所属会话，或 null |
| `valid_from/expires_at` | ISO 日期或时间，或 null |
| `semantic_key` | 最多 100 字符的语义去重键，或 null |
| `archived` | JSON 布尔值 |

已保存记录增加 `id/revision/created_at/updated_at`。列表响应是 `{"records":[],"revision":0}`。设置响应含 `enabled/advanced_enabled/cross_session_enabled/revision/schema_version`。记录可含 `evidence`（来源会话、消息 ID、原文依据和时间）及 `undo_available`。

## 管理接口

| 方法与路径 | 请求 |
|---|---|
| `GET /settings` | 读取开关与库版本 |
| `PATCH /settings` | `{"enabled":true,"confirmed":true}`；可独立或同时提交 `advanced_enabled/cross_session_enabled` 布尔值 |
| `GET /records` | 可选 `session_id`、`include_archived=false` |
| `GET /records/{id}` | 读取指定记录；会话范围记录需 `session_id` |
| `POST /retrieve` | `{"query":"靠窗座位","session_id":"chat-1","limit":8,"char_budget":4000}` |
| `POST /drafts` | 见下例 |
| `POST /drafts/{draft_id}/confirm` | `{"session_id":"chat-1","confirmed":true,"edits":{}}` |
| `POST /clear` | `{"confirmed":true}` |
| `GET /export` | 导出当前本机记录 |

### 高级记忆实验选项（2026-12-08）

Main Android 的「记忆」页提供默认收起的「高级记忆（实验性）」栏目，包含「自动记忆」和「跨对话访问」两个开关，分别使用 `advanced_enabled/cross_session_enabled`，默认关闭。三个开关独立持久化；总开关 `enabled=false` 时，高级栏目及子控件置灰、禁用，后端停止相应能力，保留子开关的选择。重复提交相同值保持修订不变，一次提交多个变化只增加一次库修订。

自动记忆在成功聊天后登记持久任务，后台从本次用户原文提取偏好、资料及有期限计划；保存原文依据，冲突转为待确认草稿。记录可编辑、删除和撤销自动变更。跨对话访问允许模型自行调用 `memory_session_search/read` 搜索及分页读取本机原始会话。实现和边界见 [高级记忆实现与验证](advanced-memory-architecture-20261208.md)。聊天继续使用 `memory_mode=off/local`，`off` 对本轮自动提取和原始会话工具同样有效。

`PATCH /settings` 至少包含一个开关，明确提交的值必须为 JSON 布尔值，不能为 null。沿用 `confirmed:true` 和本机同源限制。响应示例：

```json
{"enabled":true,"advanced_enabled":true,"cross_session_enabled":false,"revision":1,"schema_version":3}
```

导出的顶层 `schema_version` 同步升级为 3，`settings` 包含三个开关。开关变化沿用库修订检查，会使正在生成的旧记忆总结失效。

| 方法与路径 | 高级功能请求 |
|---|---|
| `GET /automatic` | 任务状态计数及待确认冲突草稿 |
| `POST /automatic/run` | 可提供聊天模型配置字段；使用本次配置唤醒队列，要求总开关与自动记忆开启 |
| `POST /records/{id}/undo` | `{"confirmed":true,"expected_revision":1,"session_id":"chat-1"}`；撤销当前版本的自动变更 |
| `POST /sessions/search` | `{"query":"北京南","current_session":"chat-1","limit":5}`；要求总开关与跨对话访问开启 |
| `GET /sessions/{id}` | 可提供 `offset=0/char_offset=0/limit=8/char_budget=8000`；依据 next_offset/next_char_offset 续读 |

聊天可提供 `memory_source_id`（1–128 字符）绑定原始用户消息；重新生成复用该值，编辑正文形成新的来源版本。Android 将其保存到请求快照和会话原始记录。回答 `memory_context.session_refs` 记录本轮实际检索或读取的会话 ID。

新增草稿：

```json
{"session_id":"chat-1","operation":"create","fields":{"kind":"preference","text":"乘坐高铁时喜欢靠窗座位","tags":["座位"],"source":"user","scope":"global"}}
```

返回 `draft_id/operation/record_id/expected_revision/fields/status/editable_fields`，其中 `status=pending_confirmation`。确认时 `edits` 可修改上述记忆字段。成功确认返回 `{"status":"saved","record":{...},"store_revision":1}`；重复确认幂等。

修改、删除和归档均先拟稿，再明确确认；修改时携带当前记录版本：

```json
{"session_id":"chat-1","operation":"update","record_id":"实际记录ID","expected_revision":1,"fields":{"text":"喜欢靠窗，优先一等座"}}
```

删除改为 `operation=delete`，归档改为 `operation=archive`，`fields={}`。确认时若记录已被其他修改更新，返回 409，客户端重读并重新拟稿。关闭开关后仍可列表、编辑、删除和导出；检索不向模型提供已关闭的记忆。

检索响应包含 `enabled/revision/records/refs/matched_reasons/truncated`；`matched_reasons` 按记录 ID 提供匹配原因，`refs` 保存实际返回的 ID 与修订号。结果受会话、有效日期、归档状态、条数和字符预算约束。

## 模型能力与卡片

`memory_search` 参数为 `query`，可选 `limit=8/char_budget=4000`。`memory_propose` 参数为 `operation=create/update/delete/archive`、`record_id`、`expected_revision`、`fields`；修改类操作必须带记录 ID。模型参数不接受会话归属，执行时使用可信请求上下文；会话范围草稿自动绑定当前会话。

开关关闭时，两项模型能力均拒绝执行。模型只能生成草稿；正式确认由管理接口处理。统一工具结果含 `status/summary/sources/cards/observation`，来源 `local:memory`。拟稿卡 `kind=memory_candidates,status=pending_confirmation`，检索卡 `kind=memory_results,status=success/empty`，详细数据位于 `data`。

聊天请求支持 `memory_mode=local/off`（默认 off）。`local` 使用本机库，`off` 本轮不附带记忆。`memory_exclude_ids` 最多 64 项，允许本轮排除指定记录。模型记忆能力只在本机 HTTP、local 模式且库已开启时开放。

聊天返回的 `memory_context` 事件与 `done.memory_context` 含库 `revision`、提供给模型的 `refs`（ID、修订、类型、来源）。这些引用表示实际送入模型上下文的记录。新版总结在调用时读取当前库快照，并拒绝保存或回显已过期修订的总结。

## 客户端契约

前端统一使用上述新接口与 `memory_mode=local/off`。请求不接受 `personal_memory`，不提供旧入口、旧格式导入或兼容路径。导出当前本机记录通过 `GET /export` 完成。

## 主动总结当前记忆

`POST /api/memory/v2/summary` 仅在用户主动请求时调用。请求示例：

```json
{"session_id":"chat-1","expected_revision":7,"memory_mode":"local","provider":"deepseek","model":"deepseek-chat","context_tokens":32000,"max_tokens":1800}
```

模型配置字段沿用聊天请求：`provider/model/api/base_url/api_key/max_tokens/context_tokens/thinking_enabled`；其中 Key 仅本次使用。`memory_mode` 只接受 `off/local`，总结动作仍要求本机记忆开关开启。`message` 可省略，总结使用固定指令；聊天历史和界面上下文不作为总结资料。接口不接受 `records` 或 `personal_memory`。

服务端每次重新读取当前已保存、未归档且当前会话可访问的全部记录；全局记录和该会话记录一起总结。日期、有效期限及冲突作为资料交给模型保留说明。`expected_revision` 可选，提供时必须与当前库版本相同。窗口不足以完整读取时返回 413，不静默截断记录。

成功响应示例：

```json
{"summary":"你乘坐高铁时偏好靠窗座位。","revision":7,"records_read":1}
```

空库返回 200、`records_read=0` 与无可总结记录提示，不调用模型。模型返回后再次读取本机开关与版本；期间关闭、清空、编辑等任何版本变化均返回 409，旧摘要丢弃。开关关闭也返回 409。模型空响应或截断返回 502，不可用返回 503，90 秒超时返回 504。请求取消直接传递至模型调用并执行清理。总结结果只作为本次响应返回，不保存为记忆或缓存摘要。

## 前端实施细节

1. 读取 `/settings` 显示开关；用户开启时提交 `PATCH /settings`。聊天请求显式使用 `memory_mode:"local"`，本次不用记忆则发送 `"off"`。
2. 管理页通过 `/records` 读取全局及指定会话记录。直接记忆和聊天候选均经过 `/drafts` → `/drafts/{id}/confirm`；确认后使用返回的新记录和 `store_revision` 更新本地视图。
3. 回答旁的记忆入口展示 `memory_context.refs`。它包含自动检索以及后续 `memory_search` 纳入本轮上下文的记录；表示提供了哪些资料，不证明模型实际上采纳了哪些内容。
4. 单次排除使用 `memory_exclude_ids`，同时作用于自动检索、模型搜索和针对该记录的修改提案。它控制本轮的记忆库访问，不删除聊天历史中已经出现的文字。
5. 当 `memory_context.stale=true` 时清掉本轮引用状态，以最终 `done` 的卡片列表为准。库版本变化后，不复用旧的异步总结或记忆候选状态。已经展示的聊天历史与记忆库是不同数据。
6. 旧 `PersonalMemoryStore` 的文本片段发送逻辑和 `/api/memory/summary` 调用应删除。Android 请求中的 `personal_memory` 不再受理；统一读取后端设置并使用新请求字段。此后端不读取或导入旧 JSON 文件。

### 时间、来源与冲突

- `plan` 必须提供 `expires_at`。有效期为 `[valid_from, expires_at)`；缺 `valid_from` 表示立即生效。建议端侧发送带时区时间，例如 `2026-12-07T00:00:00+08:00`。纯 `YYYY-MM-DD` 按 **UTC 当日零点**解释，前端日期选择器应明确转换时区后提交，避免把全天截止误作当天开始。
- 已过期记录可在管理页查看，自动检索与模型工具不使用。归档记录默认从列表隐藏，`include_archived=true` 可查看；恢复可通过 update 草稿把 `archived` 改回 false。
- Agent 创建或修改的正文固定标记 `source=agent_proposal`，模型不能指定该字段。前端从助手回复发起保存时可标记 `source=assistant`。用户确认代表同意保存，不代表运行事实已经独立核验。
- `semantic_key` 是调用方明确提供的去重键；同范围、同会话、同键冲突返回 409，要求编辑原记录。系统不声称能够自动识别所有自然语言矛盾或同义表达。
- 旅行经历和收藏继续查询 RailLog；记忆库记录偏好、资料和计划，避免维护两份旅行事实。

### 聊天响应示例

```json
{"type":"memory_context","mode":"local","enabled":true,"revision":7,"refs":[{"id":"实际ID","revision":2,"kind":"preference","source":"user"}],"stale":false,"meaning":"provided_to_model_context"}
```

`done.memory_context` 使用相同内容（不含 `type`）。`off` 返回 `{"mode":"off","enabled":false,"refs":[]}`。本机数据库默认 `memory_v2.db`，与词典库同目录；可通过 `MEMORY_DB_PATH` 指定路径。

自动检索最多 8 条、结构化记录及匹配依据合计最多 4,000 字符，零匹配保持空结果。检索使用本地词项与中文双字索引，不调用模型。模型主动选择 `memory_search` 时，使用同样的检索限制。

在启用本机记忆的请求中，思考片段先在当前模型轮次内暂存；确认记忆版本仍有效后再发布。删除、清空、关闭或相关记录自然到期会终止该轮旧结果的发布，并返回可重试说明。普通 `off` 模式的思考流保持原有行为。

## 验证与性能

全量离线回归：89 个套件，87 个完整通过，2 个含跳过（`test_train_stops`、`test_station_screen`），0 失败。后续补充的记忆专项共 **35 项通过**，涵盖确认幂等、版本冲突、原子回滚、会话隔离、本轮排除、旧字段拒绝、进行中关闭/清空/自然到期，以及新鲜快照总结。Main 精简范围导入检查通过。

在开发机 1,000 条临时记录、每类 30 次的独立检索实验中，定向匹配 p50/p95 为 0.082/0.094 ms，大范围匹配为 10.201/11.664 ms，零匹配为 0.071/0.084 ms。该测量仅包含本机 SQLite 检索，排除 HTTP、模型与端侧渲染；原始数据见 [记忆检索测量](v2-memory-latency.json)。可复跑：

```sh
LLM_MOCK=true PYTHONPATH=backend backend/.venv/bin/python backend/tests/benchmark_memory.py
```

本次交付后端和接口契约；新记忆管理界面、候选确认界面和引用展示由前端按上述接口实现。尚未进行真实模型或新记忆 UI 真机验收。
