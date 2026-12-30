# OpenRailFanAI 2.2.4 功能与缺陷扫描

2026-12-29 · `codex/main-0.1.19` · `52f757d8944f60a1a95edf444cf2cc264ead630f`

扫描覆盖 Android Main、Python 3.12 后端、保留版 WebUI、离线数据和发布镜像。按用户影响列出 **4 项 P1、6 项 P2、4 项功能与内容缺口**。P1 涉及查询结果可信度、错误详情外泄或多个入口整条流程中断。P2 涉及特定数据、交互或恢复路径。[查看测试数据和复现结果](verification/scan-20261229/results.json)。

## 优先处理

| 编号 | 影响 | 验证方式 |
|---|---|---|
| P1-1 | 六个工具页带上下文追问均返回 422 | 从 Android 源码提取标识，逐个请求 FastAPI |
| P1-2 | 生成异常时，上游错误原文可进入聊天、日志和本地历史 | 现有回归失败，合成标记复现 |
| P1-3 | 离线同号列车跨日混站，未匹配开行日也生成成功卡 | 临时 GTFS 导入、模拟断网、实际时刻接口 |
| P1-4 | 无数据支持的余票张数和晚点分钟数可原样发给用户 | 受控模型输出通过完整 Main 运行时 |

### P1-1　Android 工具台的“问 AI”请求被拦截

[工具页](../android/app/src/main/java/org/openrailfanai/app/WorkbenchExtraTools.kt#L126)构造 `source_page`，[请求序列化](../android/app/src/main/java/org/openrailfanai/app/ChatModels.kt#L48)将其放入 `ui_context`。[后端允许值](../backend/app/ui_context.py#L9)漏了下列六个标识。

| 页面 | 实际发送值 |
|---|---|
| 时刻表 | `train_schedule` |
| 余票票价 | `ticket_query` |
| 交路 | `emu_routing` |
| 机位 | `photo_spot_search` |
| 热梗与科普 | `rail_knowledge_lookup` |
| 数据导出 | `data_export` |

在工具页查到结果后，点“问 AI”并发送。用同样的字段请求 `POST /api/chat/stream`，六次都在 `body.ui_context.source_page` 返回 422。对照值 `station_screen` 通过校验。建议统一两端页面标识，给每个入口补请求契约测试。还应绑定实际查询参数和结果。以[余票页](../android/app/src/main/java/org/openrailfanai/app/WorkbenchExtraTools.kt#L265)为例，追问读取当前输入框的起终站和旧结果摘要，遗漏查询日期，改站名后直接追问还会混入未提交的输入。

### P1-2　普通聊天响应包含上游异常详情

[运行时](../backend/app/agent_v2/runtime.py#L335)和[流式适配器](../backend/app/api/chat.py#L170)将异常链和堆栈写进 `error.detail` 与 `done.error_detail`。[全局 500 处理](../backend/app/main.py#L121)也返回详情，[Android](../android/app/src/main/java/org/openrailfanai/app/MainComposeActivity.kt#L1000)会将详情保存到消息元数据。

用包含 JSON 格式 `api_key` 字段的合成异常复现。无固定前缀的测试标记同时出现在两个事件、异常链、堆栈及临时 JSONL 文件。[当前脱敏](../backend/app/error_journal.py#L29)遗漏了带引号的字段名。四个既有套件的五个失败用例也检出了异常原文。此实验使用虚构值，无法据此判断真实凭据是否曾外泄。

建议聊天和 HTTP 错误只返回可公开的摘要、分类、错误编号。本地诊断按字段和异常来源过滤，保留通过编号查阅的能力。验收同时覆盖嵌套异常、结构化字段、日志文件和 Android 历史。

### P1-3　离线时刻表忽略开行日历和行程身份

[更新流程](../backend/app/updates/service_calendar.py#L71)导入行程与开行日。[读取函数](../backend/app/data/dict.py#L96)按车次名或行程 ID 匹配后，只按站序排序。[实时失败后的回退](../backend/app/tools/train_schedule.py#L563)没有传入日期，却把查询日期填入返回值。

临时库内设置同号 G1，12 月 29 日为甲 08:00 → 乙 09:00，30 日为甲 12:00 → 丙 13:00，31 日无匹配服务。模拟实时站点解析超时，三日的 `POST /api/capabilities/train_schedule` 均返回成功卡，站序都是 **甲 08:00 → 甲 12:00 → 乙 09:00 → 丙 13:00**。当前本机旧库中 13,891 条非占位行程的短车次名各不相同，混站复现使用了新格式样本。

建议先按开行日选出候选行程，再按单个 `trip_id` 展示。对同日多行程、日历覆盖之外、旧库无日历分别给出明确状态。无日历时保留有来源说明的参考站序。

### P1-4　缺少实绩和票务依据时仍能输出具体数字

在没有调用任何数据工具的情况下，将模拟模型输出送入 [Main 发布流程](../backend/app/agent_v2/runtime.py#L268)。下表全为测试语句。

| 模拟文本 | 实际结果 |
|---|---|
| G1 今天二等座仅剩 5 张。 | 正文原样发布，`degraded=false` |
| G1今天晚了12分钟。 | 正文原样发布，`degraded=false` |
| G1今天08:00发车。 | 替换为缺少有效记录的说明 |

[事实判断](../backend/app/agent_v2/output.py#L17)覆盖了时刻、金额和部分关键词，遗漏席别加剩余张数以及部分实绩表述。建议按车次、日期、区间、席别和查询时间核验余票，按实绩来源核验晚点分钟数。测试应包含无工具、空结果、请求失败、仅有图定表和有对应证据五种状态。

## 其他影响使用的问题

| 编号 | 现象与证据 | 建议与验收 |
|---|---|---|
| P2-1 | **镜像漏报更新。** [同步脚本](../scripts/sync_releases_to_cloudfront.py#L227)默认只取最近 5 条，[客户端](../backend/app/updates/github.py#L128)接受首个合法列表，[数据包检查](../backend/app/updates/data_pack.py#L81)遇到不足 50 条就结束。模拟前 5 条都是应用、第 6 条是数据包，镜像路径报告“尚未发布”，源站路径识别 `data-20261201`。反向排列时，软件检查也会漏掉 v2.2.4。 | 分别生成软件与数据索引，或在目标类型缺失时继续查完整发布列表。验收两种发布顺序及不同架构。该实验未读取线上镜像。 |
| P2-2 | **长回复阻断下一轮。** 运行时成功生成 16,001 字符。浏览器抓到下一轮[原样回传](../frontend/src/main.js#L733)，[后端](../backend/app/models.py#L17)在 `history[0].content` 返回 422，16,000 字符通过。[Android](../android/app/src/main/java/org/openrailfanai/app/MainComposeActivity.kt#L815)也只限制条数。 | 按请求预算裁剪或摘要化发送的历史，保留本地完整原文。覆盖追问、编辑与重试。 |
| P2-3 | **移动 WebUI 完成后仍显示生成中。** 在 390 × 844 Chromium 中发送普通问题，收到 `answer` 和 `done` 后，发送键已复位，回答行仍为 `has-loading`，停止提示保留，复制与重新生成被隐藏。刷新后恢复。[界面同步](../frontend/src/main.js#L2890)早于[清除标记](../frontend/src/main.js#L2982)。 | 在完成、停止、异常的共同收尾处重新同步界面。验收无需刷新即可重新生成、查看用量。[完成时截图](verification/scan-20261229/web-done.png) · [刷新后截图](verification/scan-20261229/web-reload.png) |
| P2-4 | **Android 页面上下文会串会话，重生成又会丢失。** 静态追踪发现 [待发送上下文](../android/app/src/main/java/org/openrailfanai/app/MainComposeActivity.kt#L97)只有一份。[切换会话](../android/app/src/main/java/org/openrailfanai/app/MainComposeActivity.kt#L496)恢复文字草稿时未切换上下文。[请求快照](../android/app/src/main/java/org/openrailfanai/app/MainComposeActivity.kt#L837)保存后才读取该字段。 | 用会话 ID 绑定待发送页面，将已发送的页面快照纳入重放。验收 A 附加新闻后切到 B、回到 A 发送、重生成 A 三步。 |
| P2-5 | **Android 工具台部分按钮点击无效。** [公共卡片容器](../android/app/src/main/java/org/openrailfanai/app/WorkbenchExtraTools.kt#L1337)给操作、重试和设置传入空回调。[交路记录](../android/app/src/main/java/org/openrailfanai/app/ScheduleCard.kt#L588)和[空结果](../android/app/src/main/java/org/openrailfanai/app/ScheduleCard.kt#L889)依赖这些回调。静态确认。 | 接入工具台查询与跳转。逐个点击“查看该车次时刻”“更换日期”“查看最近记录”和失败重试，确认各触发一次对应动作。 |
| P2-6 | **模型中断时发布未筛选的机位候选。** 注入含 5 个候选的卡片，正常回复只提到一个，最终发布一个。模拟工具成功后模型异常，[异常路径](../backend/app/agent_v2/runtime.py#L321)跳过筛选，最终发布全部 5 个。 | 保留已经核验的事实，推荐类卡片等待筛选成功后再展示，或清楚标识原始候选。覆盖中断与重试。 |

## 功能与内容缺口

1. **历史正晚点没有接入 Main 聊天。** [底层注册](../backend/app/tools/registry.py#L163)成功，独立测试通过。[模型工具列表](../backend/app/agent_v2/tools.py#L118)没有对应项，直接调用 `/api/capabilities/train.delay_history` 返回 422“未知工具”。[产品主页](../site/main.js#L173)另有查询实现。建议 Main 接入车次、车站和榜单三种查询，并显示样本数和实际覆盖日期。
2. **票价对比算法尚无产品调用。** [票价模块](../backend/app/data/fare_analytics.py#L136)已有价格、耗时的帕累托筛选和快照导入。扫描未找到业务调用。可从余票页提供“更快或更便宜”的可解释对比，分别标出执行票价和参考价。
3. **WebUI 与交互约定有差距。** [流式请求](../frontend/src/main.js#L2671)缺少逐轮思考开关，页面缺少 AI 合并风格指令入口。移动端实测交路卡隐藏整组操作，时刻卡重生成按钮高度仅 24 CSS 像素；两种卡都在正文之后，统计行隐藏。见[样式](../frontend/index.html#L1022)、[排序逻辑](../frontend/src/main.js#L1014)和[设计边界](ui-design-boundaries.md)。
4. **WebUI 版本信息过时。** [使用许可](../frontend/src/pages.js#L165)与[关于页](../frontend/src/pages.js#L204)仍显示 MIT。[仓库许可](../LICENSE#L1)将 v2.2.3 及以前与 v2.2.4 起的 MITNC-1.0 分开说明。建议从发布元数据生成统一展示。

## 验证范围和回归结果

| 项目 | 本轮结果 |
|---|---|
| Python 3.12.15 默认离线脚本 | 113 套，105 套完整通过，2 套跳过真实 12306 联调，6 套失败 |
| 另行运行的 4 个 Python 文件 | 15 项通过 |
| Android | 18 项 JVM 测试通过，Release Kotlin 编译成功。设备端操作尚待验证 |
| WebUI | 11 个 Node 测试文件通过。独立 Chromium 移动视口用固定 SSE 与仓库卡片样本复测 |
| 数据与模型 | 受控模型、临时 SQLite 和模拟 HTTP。真实 12306、rail.re、模型供应商及线上下载可用性未验收 |

失败归因分三组，避免把不同层的回归重复计为产品问题。

- `test_personality_runtime`、`test_assistant_runtime`、`test_agent_v2_runtime`、`test_agent_v2_api` 共 5 项失败，对应 P1-2。
- [test_hardening](../backend/tests/test_hardening.py#L367) 检出默认脚本漏登记下方四个套件。特别是 `test_service_calendar.py`，直接运行文件会以 0 退出而未执行测试，须用 unittest 加载或补入口。
- [test_data_sync_resilience](../backend/tests/test_data_sync_resilience.py#L609) 固定断言首个下载地址是 GitHub，默认路径已优先用 CloudFront。仅对该用例设置 `ORFA_CDN_HOSTS=''` 后通过。该失败反映断言过时，P2-1 有独立的清单复现。

从仓库根目录复跑主要检查，建议给错误日志和任务状态指定临时目录。

```bash
review_tmp="$(mktemp -d)"
export ORFA_ERROR_LOG_PATH="$review_tmp/errors.jsonl"
export DATA_STATE_DB_PATH="$review_tmp/data_state.db"
export LLM_MOCK=true
bash backend/tests/run_all.sh --offline
(cd backend && PYTHONPATH=tests:. .venv/bin/python -m unittest \
  test_delay_history_and_cdn test_error_journal test_fare_analytics test_service_calendar)
node --test frontend/tests/*.test.mjs
export JAVA_HOME="$PWD/.android-build/jdk17/Contents/Home"
export ANDROID_HOME="$PWD/.android-build/sdk"
export GRADLE_USER_HOME="$PWD/.android-build/gradle-home"
(cd android && ../.android-build/gradle-8.11.1/bin/gradle \
  :app:testDebugUnitTest :app:compileReleaseKotlin --offline --no-daemon)
```
