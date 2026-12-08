# 高级记忆（实验性）：实现与验证

日期：2026-12-08。用户采纳自动记忆架构，并要求高级记忆为可展开栏目，包含自动记忆及模型可自行调用的跨对话访问。关闭「启用跨对话记忆」后，高级栏目整体置灰。

## 界面与总开关

Main Android 的「侧栏 → 记忆 → 个人记忆」中，高级记忆默认收起，展开后包含两个独立开关：

- **自动记忆**：从新提交的用户消息中整理明确的本人偏好、资料和有期限计划。记录展示原文依据，可编辑、删除或撤销自动变更。
- **跨对话访问**：允许模型按需搜索本机其他会话，再分页读取原始消息。说明相关片段会发送给当前模型服务商。

两个选项默认关闭，选择保存在本机 SQLite。总开关关闭后，栏目标题和内部开关置灰且禁用，子选项的值保留；后端同时停止记忆检索、自动处理及原始会话工具。本轮 `memory_mode=off` 也停止本轮记忆读取、提取和跨会话访问。

实现入口：[折叠栏目](../android/app/src/main/java/org/openrailfanai/app/AdvancedMemoryOptions.kt)、[记忆页](../android/app/src/main/java/org/openrailfanai/app/PersonalMemorySection.kt)、[接口客户端](../android/app/src/main/java/org/openrailfanai/app/MemoryV2Repository.kt)。

## 自动记忆处理链

```mermaid
flowchart TD
    A[已提交的用户消息及稳定ID] --> B[回答完成后登记持久任务]
    B --> C[当前服务商提取结构化候选]
    C --> D[原文依据、类型、期限和语义槽位校验]
    D --> E[事务保存记忆及来源]
    D --> F[冲突转为待确认草稿]
    E --> G[后续问题中按需检索]
    E --> H[查看依据、编辑、删除或撤销]
```

[持久存储](../backend/app/memory_v2/advanced_store.py) 与 [后台执行器](../backend/app/memory_v2/automatic.py) 采用以下规则：

1. 只处理总开关、自动记忆及本轮记忆都开启时的新用户消息。本人表达以「我／本人」为入口；显式不要记忆及凭据类表达跳过。带本轮排除记录的请求也跳过自动整理。
2. 原始消息 ID 随 Android 请求快照保存，重新生成复用 ID，修改正文形成新的来源版本。旧版本中仍未被用户编辑的自动记录可随来源修订撤回。
3. SQLite 任务按会话、消息 ID、正文哈希及提取器版本去重。记录状态为 pending/running/retry/done/failed/cancelled，使用租约恢复被中断的工作。
4. 每次成功聊天最多处理三个待办任务，每个模型调用最多 35 秒、最多返回四条候选；失败最多尝试三次，重试间隔按尝试次数递增。剩余工作在后续聊天或「刷新并继续整理」时恢复。
5. 使用当前请求的模型配置。任务不保存 API Key 或模型异常正文；临时凭据随进程结束失效后，由后续请求提供可用配置继续处理。演示模型模式不调用真实提取器。
6. 每条候选必须有本次消息中逐字存在的本人证据，类型为 preference/profile/plan。假设、引用、临时偏好和不确定表述经过程序检查；计划必须有未来的 ISO 截止时间。相对日期按来源提交时刻和中国铁路业务时区解释。
7. 语义键与适用条件共同定位槽位。相同记录增加来源，明确改口可替代原值；其他冲突生成现有确认卡片。撤销新增会删除该项，撤销更新恢复上一版本，并保留拒绝自动重建的最小去重标记。
8. 总开关或自动记忆关闭、清空后，处理代次和任务租约失效。写入事务重新检查，旧结果不能在关闭后重新入库。删除和清空清理正文、索引、依据与变更历史，已处理来源的最小哈希标记用于阻止旧任务重放。

管理记录展示最近四条来源依据；检索返回最近一条精简依据，沿用八条、4,000 字符的上下文预算。正式记录仍由结构化字段承载，模型总结按需生成。

程序可核对原文片段、字段、开关和事务一致性；候选语义是否准确仍需要真实模型样本评估。当前检索使用本地词项与中文双字索引。自然语言同义归并、隐含冲突及向量召回属于后续实验。

## 模型自行访问原始会话

[会话读取器](../backend/app/memory_v2/sessions.py) 只读客户端原有的 `state.json`，不另存一份对话。Main Android 启动时通过 `SESSION_STATE_PATH` 指向应用私有会话文件；桌面部署可设置该环境变量，默认读取词典库同目录下的 state.json。

模型获得两项工具：

| 工具 | 行为 |
|---|---|
| `memory_session_search` | 搜索其他会话的标题与消息；返回真实会话 ID、命中消息 ID、位置和原文摘录；最多五个会话 |
| `memory_session_read` | 按会话 ID 分页读取原始角色、正文和时间；最多十二条片段、12,000 字符；长消息通过 next_offset/next_char_offset 继续读取 |

工具默认读取预算为八条、8,000 字符。结果标注截断和续读位置。设置、服务商凭据、附件内容、模型思考等元数据不会作为会话记录返回。原文只代表当时的表达，角色和日期随内容保留。

工具调用前检查本机请求、本轮记忆和总开关；跨对话访问另有独立校验。模型接收历史摘录后，关闭设置或会话文件发生变化会阻止该轮旧结果继续发布。回答的 memory_context 含 session_refs，Android 保存在回复元数据，并展示本轮提供的历史会话数量。

访问范围为客户端当前保存的记录。现有客户端每个会话最多留存 120 条消息，已经删除或被历史保留策略移除的正文无法通过此接口恢复。读取器对源文件设置 32 MiB 上限。

## 存储和接口

数据库从 schema 1/2 在事务中迁移到 schema 3，保留开关、原记录及待确认草稿。新增 cross_session_enabled、处理代次、持久任务、证据、可撤销变更及最小拒绝标记。display card schema 继续使用 2。

[完整 API 契约](v2-memory-api.md) 中补充了：

- `PATCH /api/memory/v2/settings`：三个开关按字段独立修改。
- `GET /api/memory/v2/automatic`：任务计数和冲突草稿。
- `POST /api/memory/v2/automatic/run`：用本次模型配置继续处理持久任务。
- `POST /api/memory/v2/records/{id}/undo`：按当前修订撤销自动变更。
- `POST /api/memory/v2/sessions/search` 与 `GET /api/memory/v2/sessions/{id}`：本机受控的原始会话检索和分页读取。

## 验证

后端使用临时 SQLite、原始会话文件及受控模型输出，验证真实存储与实际工具循环；真实服务商的提取准确率及 token 成本尚未测量。

本次后端定向回归 **115 项通过**；Main Android 主代码与测试代码编译通过，独立 Android 14 模拟器上的 **2 项原生交互通过**，收起、展开、禁用三张正式截图完成核对。原生运行清单见 [验收证据](../acceptance/runs/advanced-memory-20261208-200950/manifest.yaml)，汇总与源码绑定见 [验证记录](verification/advanced-memory-20261208.json)。

定向回归命令：

```sh
cd backend
PYTHONPATH=. LLM_MOCK=true .venv/bin/python -m unittest tests.test_memory_advanced tests.test_memory_sessions tests.test_memory_v2_store tests.test_memory_v2_api tests.test_memory_v2_chat tests.test_memory_v2_summary tests.test_prompt_bundle tests.test_agent_v2_tools tests.test_agent_v2_access tests.test_agent_v2_api tests.test_agent_v2_runtime tests.test_agent_v2_staging tests.test_personality_runtime tests.test_assistant_runtime -q
```

原生定向交互与正式截图通过以下入口生成；包含收起、展开和总开关关闭后的置灰状态，以及真实 Main 记忆页的开关操作：

```sh
./scripts/acceptance.sh --advanced-memory
```

验收结果与截图哈希写入 acceptance/runs 的运行清单，索引保存在 acceptance/index.yaml；未通过或待评审状态保存在 acceptance/_failed/index.yaml。正式结果以本次验证记录为准。
