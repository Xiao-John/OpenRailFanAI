# ORFA v2.2.1 代码审查

审查日期：2026-12-11（Asia/Tokyo）。基线：`216ee13a4f303b28d2880fa0feaaec96e995c291`，`VERSION=2.2.1`；开始审查时工作区干净。

范围为 Android Main、Python 3.12 后端及保留 WebUI。执行了离线回归、临时 SQLite/会话文件复现，以及当前 Android 类的宿主 JVM 验证。新增文件为本报告、验证记录和复现工具。

本次确认 **6 处产品行为缺陷**，另有 **1 处并发存储风险在组件级复现**。没有将当前测试失败直接当作产品缺陷。

## 确认的产品行为缺陷

### A01 · P2 · 缺少 done 的流式回复被标记为成功完成

位置：[ChatRepository.kt:179](../android/app/src/main/java/org/openrailfanai/app/ChatRepository.kt#L179)、[ChatUiState.kt:122](../android/app/src/main/java/org/openrailfanai/app/ChatUiState.kt#L122)。

`readSseEvents` 在 EOF 时直接返回，`streamRequest` 没有校验是否收到 `done`，随后构造 `error=null` 的结果；状态机据此进入 `COMPLETED`。因此 HTTP 200 的流被提前关闭，或代理在上游完成前结束转发时，残缺回答也会保存为正常回答。缺失的最终卡片、来源、用量和错误状态随之丢失。

复现：本机 HTTP 服务只发送一个 `answer` 事件后关闭响应，没有发送 `done`。运行当前编译的 `ChatRepository` 和 `ChatStateMachine`，得到：

```json
{"answer":"PARTIAL_ANSWER_WITHOUT_DONE","error":null,"phase":"COMPLETED"}
```

建议在客户端记录完成事件；EOF 前未收到有效 `done` 时返回明确的中断状态，同时保留已收到的正文和卡片以供重试。

### A02 · P2 · 聊天中的数据库导出被通用文件路由截走

位置：[ChatRepository.kt:54](../android/app/src/main/java/org/openrailfanai/app/ChatRepository.kt#L54)、[AppAgent.kt:26](../android/app/src/main/java/org/openrailfanai/app/AppAgent.kt#L26)、[agent.py:233](../backend/app/agent.py#L233)。

客户端将包含「导出」的消息直接送入 `/api/agent/run`。例如「导出上海局 CR400BF 动车组档案为 CSV」会进入文档处理模型；该路径只提供用户文字、附件和聊天历史，不执行 Main Agent 的 `local_data_export` 或本地数据库筛选。

复现：运行当前 Android 客户端类并记录本机 HTTP 请求，导出请求只访问 `[/api/agent/run]`，结果意图为 `file_tool`。检查该后端函数可确认它调用 `chat_structured` 生成文件方案，未接入数据库工具。单独调用数据库导出工具的现有测试不能覆盖这个客户端路由。

影响：自然语言数据库导出无法保证来自真实库内容，可能要求用户额外提供资料，或只根据已有文本生成文件。工具台的明确数据库导出入口与此路径不同。

建议将本地数据导出意图交给共享 Agent 工具链；通用文档操作路由保留明确附件处理和已提供资料的文件生成，并验证导出来源。

### A03 · P2 · 后台自动记忆写入会中断无关的前台回答

位置：[context.py:79](../backend/app/memory_v2/context.py#L79)、[advanced_store.py:213](../backend/app/memory_v2/advanced_store.py#L213)、[runtime.py:246](../backend/app/agent_v2/runtime.py#L246)。

当前失效检查比较整个记忆库的 `revision`。上一轮的异步记忆任务在下一轮模型生成期间保存任何记录，都会改变全库版本；即使本轮检索结果为空，也会被判为旧记忆结果，丢弃正常回答并要求重问。

复现：在当前问题未提供任何记忆的条件下，于受控模型返回前完成上一条偏好的 `apply_auto`。本轮返回 `stale=true`，错误为「个人记忆已变更，本次旧记忆结果已停止发布，请重新提问。」实际模型已经产生的正常回答被替换。

影响：正常开启自动记忆并连续聊天，或多个会话同时生成时，后台整理完成会使前台请求失败；当前版本新增的多会话后台生成扩大了这个交叠窗口。

建议区分关闭/清空/删除等授权和撤回事件，与不影响本轮已提供记录的新增事件；针对本轮实际引用记录校验修订和有效期，并保留总开关关闭的即时失效语义。

### A04 · P2 · 修改主题或其他会话会使跨对话读取失效

位置：[sessions.py:20](../backend/app/memory_v2/sessions.py#L20)、[context.py:90](../backend/app/memory_v2/context.py#L90)。

跨对话工具的版本依据是整个 `state.json` 的 inode、体积和 mtime。这个文件还承载主题、当前会话、草稿、配置及其他会话。任何原子写入都会改变该标识；`still_current` 随后将已经读取的历史资料判为失效。

复现：模型读取原始会话后，只为同一个 JSON 增加 `railfan_theme=dark`，原始会话正文保持完全相同。回答仍返回 `stale=true` 和上述要求重问的错误。

影响：用户改外观、切换会话，或另一个会话完成保存时，当前跨对话回答可能被中断。

建议为被引用会话/消息建立正文或修订标识，校验这些来源的删除和变化；设置字段和无关会话的变化不应让相同历史正文失效。

### A05 · P2 · Android 编辑消息丢失原始来源标识，旧自动记忆无法撤回

位置：[MainComposeActivity.kt:660](../android/app/src/main/java/org/openrailfanai/app/MainComposeActivity.kt#L660)、[MainComposeActivity.kt:758](../android/app/src/main/java/org/openrailfanai/app/MainComposeActivity.kt#L758)、[advanced_store.py:103](../backend/app/memory_v2/advanced_store.py#L103)。

`editUserMessage` 构造的 replay 仅包含新正文和附件，未携带原请求或消息中的 `memory_source_id`。随后 `submitQuery` 生成新 UUID；后端只能按相同 `session_id + source_id` 识别消息修订，因此把编辑当成新来源，保留旧来源记忆。

复现方式为**Android 调用链静态确认 + 后端相同标识映射复现**：先由原消息 ID 保存「通常喜欢靠窗」，再按 Android 编辑路径的新 ID 提交「通常喜欢靠过道」。原来的靠窗记忆继续有效，新值仅生成冲突草稿。若编辑后正文不再是个人偏好，旧记忆也无法通过来源修订被撤回。

建议编辑时复用原始消息 ID，并为正文增加来源版本；将编辑/截断产生的来源撤回作为明确的同步操作，避免依赖新回答成功才修正旧来源。本次未进行此场景的设备 UI 复现。

### A06 · P2 · 同文计划延期被回报保存成功，截止时间仍为旧值

位置：[advanced_store.py:213](../backend/app/memory_v2/advanced_store.py#L213)。

自动合并仅使用 `previous['text'] == fields['text']` 判定相同内容。这条分支增加全库修订和证据，却跳过 `_write`；`expires_at`、`valid_from`、标签等变化因此没有保存。明确改口产生的 `replace=true` 也无法越过相同正文分支。

复现：相同槽位和标题的计划原截止时间为次日，用户明确表示延期一周；候选带新 `expires_at` 和替代标记。接口返回该记录在 `saved` 中，实际截止时间仍为次日，记录修订仍为 1。

影响：延期计划按旧日期提前过期，或缩短期限的计划继续被使用。建议比较完整业务字段，仅在业务内容全部相同后合并证据；有效期变化应写入新记录修订和可撤销历史。

## 有条件的存储风险

### R01 · P1 候选 · state.json 的两个存储器没有共享事务锁

位置：[ConversationStore.kt:194](../android/app/src/main/java/org/openrailfanai/app/ConversationStore.kt#L194)、[ConversationStore.kt:212](../android/app/src/main/java/org/openrailfanai/app/ConversationStore.kt#L212)、[MainSettingsRepository.kt:43](../android/app/src/main/java/org/openrailfanai/app/MainSettingsRepository.kt#L43)、[MainSettingsRepository.kt:259](../android/app/src/main/java/org/openrailfanai/app/MainSettingsRepository.kt#L259)。

会话存储使用实例级 `@Synchronized`，配置存储使用另一把静态锁；它们都对 `state.json` 进行全文件读改写，并共用 `state.json.tmp`。不同存储器并发写入时既可能覆盖更新，也会发生临时文件重命名冲突。

**组件级已复现**：当前编译的两个存储器在宿主 JVM 的临时目录中分别写入 80 条消息和 80 次主题设置。一轮中 78 次消息调用返回成功，最终该会话保留 0 条消息，并出现写入异常；另一轮保留 10 条。确切数量取决于线程调度。

**实际操作触发尚待设备验证**：多数常规 UI 写入在主线程执行。额外需要验证的是旧配置迁移在 `Dispatchers.IO` 中通过 `requestLlmSpec → loadOrMigrateLlm` 写入的情形，以及 Activity 生命周期交叠；仅凭组件压力实验不能声称普通单线程点击必然丢数据。

建议统一同一路径的读改写锁或存储事务；每次写入使用唯一临时文件。唯一临时文件只能消除命名冲突，还需要处理旧快照覆盖问题。

## 验证范围与现有回归状态

执行 `LLM_MOCK=true bash backend/tests/run_all.sh --offline`：

| 结果 | 套件数 |
|---|---:|
| 完整通过 | 97 |
| 含跳过 | 2 |
| 失败 | 3 |
| 环境跳过 | 0 |
| 合计 | 102 |

含跳过的套件为 `test_train_stops`、`test_station_screen`。失败项分别为：

- `test_release_publish`：假 Git 的返回映射缺少 `git add -- VERSION`，而实现和该测试后面的断言均要求此调用，发生 `KeyError`。
- `test_frontend_store`：两个旧断言要求浏览器明文保存并恢复 API Key，与当前禁止明文持久化的实现和项目约束冲突。
- `test_fuck_cr`：将对照表条目数固定断言为 1518，当前输入为 1522；本次没有据此判定对照内容错误。

Main Kotlin 使用现有工具链编译通过。A01/A02 的宿主 JVM 实验执行真实的编译后类，网络来自本机固定响应；R01 执行真实存储器，目录为临时目录。A03/A04/A06 使用真实临时 SQLite、会话文件及受控模型结果；A05 的端侧标识映射来自源码追踪。

本次未运行 Android 真机/模拟器 UI、真实模型准确率或公网铁路数据时效验证。新问题未被现有通过测试覆盖，不能用通过套件数推导这些路径无缺陷。

## 复现入口与证据

```sh
LLM_MOCK=true backend/.venv/bin/python scripts/audit/reproduce_20261211.py
backend/.venv/bin/python scripts/audit/reproduce_android_20261211.py
```

- [后端复现工具](../scripts/audit/reproduce_20261211.py)
- [Android JVM 复现入口](../scripts/audit/reproduce_android_20261211.py)
- [HTTP/流式与导出路由夹具](../scripts/audit/AndroidStreamAudit.java)
- [存储并发夹具](../scripts/audit/AndroidStorageAudit.java)
- [完整输出、基线与源码哈希](verification/code-review-v2.2.1-20261211.json)

离线回归日志保存在本机 `.ai/review-20261211/offline-tests.log`，验证 JSON 记录其 SHA-256。建议先处理 A01/A02 的聊天完成与路由问题、A03/A04 的失效粒度，再补齐 A05/A06 的来源修订和计划字段合并；R01 优先完成设备上的迁移并发验证。
