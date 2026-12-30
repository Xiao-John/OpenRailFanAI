# ORFA 如何让模型写出可操作的铁路回答

研究记录 · 2026-12-29

建议把**文字、数据引用、交互视图**视为同一条回答的组成部分。模型选择讲什么、按什么顺序讲、给用户哪些操作。铁路工具产生可核对的数据，客户端负责排版和计算。用户拖动滑块、换排序、勾选车次时直接看到结果，点「按这个选择继续问」时模型才需要再参与。

## 先看最适合 ORFA 的例子

> 南京南到上海虹桥，我想晚点出发又想早点到。两趟车怎么选？

模型可以先说明两种偏好会导向不同答案，然后插入一组同站对的列车时间轴，最后分析多留几分钟和早到几分钟各自的价值。把「最早能到南京南的时间」作为可拖动的条件。用户改时间后，客户端用停站表重新判断能赶上的车，并明确标出被排除的原因。用户选择其中一趟再点「查票」，才发起一次票价查询。

这一小段交互有三条可检验的规则。

- 到发值取自目标区间的停站记录。只有始发终到信息时，不能把全程时间当作区间时间。同名城市的不同车站需要分别列出。
- 视图注明日期、图定或实时、查询时间和来源。日期跨午夜时按含日偏移的时刻计算。数据不足时保留已知记录，说明欠缺的字段。
- 正文记录模型给出建议时采用的初始条件。用户调整后，在组件内展示当前条件和新结果。继续提问携带选中车次、站对、日期及条件快照，之前的回答可以照原样重读。

## 两个同名项目各自解决了什么

| 项目 | 如何产生交互内容 | 对 ORFA 最有用的部分 |
|---|---|---|
| [CopilotKit / OpenIntelligentUI](https://github.com/CopilotKit/OpenIntelligentUI) | Python 代理接入 CopilotKit 和 AG-UI，Jev 为每次新提问选择展示方式。精确数值表使用 A2UI，自定义图形和计算器通过隔离的网页渲染。[展示选择](https://github.com/CopilotKit/OpenIntelligentUI/blob/main/docs/visualization-routing.md) | 以用户要做的事决定视图。读精确时刻用表格，比较候选车次用时间轴，调整条件用交互控件。 |
| [Thesys / open-intelligent-ui](https://github.com/thesysdev/open-intelligent-ui) | 模型输出 OpenUI Lang，组件库定义可用的控件、函数和动作。示例应用自行扩充地图、图片和复制能力。[组件注册代码](https://github.com/thesysdev/open-intelligent-ui/blob/main/src/lib/library.ts) | 从 ORFA 现有 Compose 组件生成可用能力清单，让模型按需组合。用户选择和派生结果保留在本地。 |

CopilotKit 的 [代理提示词](https://github.com/CopilotKit/OpenIntelligentUI/blob/main/apps/agent/src/prompt.py) 和 [架构说明](https://github.com/CopilotKit/OpenIntelligentUI/blob/main/docs/architecture.md) 显示，浏览器可以先渲染预览，再启动带交互的隔离页面。控件值需要在追问时显式传回。它的示例数据工具返回整份样本，铁路查询仍应使用 ORFA 自己的工具。引入 Jev 还会增加独立的路由请求和配置依赖。

Thesys 的 [聊天处理代码](https://github.com/thesysdev/open-intelligent-ui/blob/main/src/lib/chat-handler.ts) 同时提供网关和直连模型路径。两种路径的输出校正能力有差别。评估时应使用 ORFA 用户实际配置的模型，并分别统计解析成功和交互正确。它的 [消息协议](https://www.openui.com/docs/openui-lang/message-protocol) 将可重放的回答与表单状态一起保存。[增量编辑](https://www.openui.com/docs/openui-lang/incremental-editing) 则允许按名称合并变更，适合持续编辑的工作台。

## Android 接入成本

直接读取下列 AAR 的 `AndroidManifest.xml` 与 `META-INF/com/android/build/gradle/aar-metadata.properties`，得到以下构建约束。

| 项目或发布件 | 最低 Android API | 编译 SDK | 核对依据 |
|---|---:|---:|---|
| ORFA Android Main | 24 | 35 | [应用构建配置](../android/app/build.gradle.kts)，[插件版本](../android/build.gradle.kts) |
| OpenUI Compose 1.3.0、1.3.1 | 26 | 至少 37 | [Maven Central](https://central.sonatype.com/artifact/com.openui/openui-compose/1.3.1)，[Compose SDK](https://www.openui.com/docs/api-reference/kotlin-lang) |
| AndroidX A2UI engine、model 1.0.0-alpha03 | 24 | 至少 37 | [AndroidX 发布说明](https://developer.android.com/jetpack/androidx/releases/a2ui)，[组件目录与渲染 SDK](https://a2ui.org/concepts/sdks/) |

OpenUI Compose 1.3.1 的发布依赖还包括 Compose 1.12.1 和 Kotlin 标准库 2.4.21。ORFA 使用 Compose 1.9 系列和 Kotlin 2.2.21。直接升级会扩大测试范围，采用 OpenUI 还要考虑 Android 7.0 和 7.1 用户。AndroidX 两个基础包的最低系统版本与 ORFA 一致，仍需验证完整渲染器和依赖树。以上为发布件检查，未在主工程里安装这两套 SDK。

## 与本轮实现的衔接

1. [模型输出解析](../backend/app/agent_v2/card_curation.py) 按引用位置生成有序内容块。模型可以输出纯文字、单张卡、连续卡、夹在两段说明之间的卡。一个批量结果可整体引用，也可按子车次引用。机位卡的每处引用可单独选取地点。
2. [后端事件](../backend/app/agent_v2/runtime.py) 按块发送 `answer` 和 `display_result`。`done.answer` 保留无内部标记的正文，卡片的 `answer_offset_utf16` 供 [Android](../android/app/src/main/java/org/openrailfanai/app/RichReply.kt) 和 [Web](../frontend/src/main.js) 还原位置，兼容表情符号。旧消息按原有顺序展示。
3. [模型传输层](../backend/app/llm/agent.py) 仍会等模型完成本轮工具调用判定和回答组装，随后按顺序发布内容。当前的交错事件可以复现排版。首段文字能否在模型生成完成前显示，需要单独测量和改造。
4. [卡片动作](../backend/app/agent_v2/actions.py) 已能从交互直接调用工具。[页面上下文](../backend/app/ui_context.py) 能承载当前选择。后续优先复用这两条路径，减少为每种卡片再设计一次接口的成本。

## 验证边界

- 通过 ORFA 的聊天流接口调用本地供应商的 `gpt-6.1-sol`，开启思考。两车对比使用固定的两张时刻表数据，模型输出 878 字正文，顺序为文字、G1 卡、文字、G936 卡、文字。固定票价样本保留 1,530 字。本地 G1 时刻库样本保留 862 字。上述样本的无标记正文、拼接后的事件文本和最终回答逐字一致。
- 单独用本地时刻库查询 G1 和 G3。一次批量调用取得两趟车后，用预设的模型引用顺序先展示 G3 再展示 G1，两张卡分别保留 5 站、7 站。这项测试验证了真实批量结果能拆分，模型能否自发选择拆分仍需另测。
- Android 模拟器验证了保存的机位卡出现在指定两段文字之间，复制顺序一致。Web 测试验证了多卡重载和长回答追问。两套外部框架的表现尚未纳入对比测试。

## 列车交互比较器第一版

Android 和 Web 通过 `train_comparison_v1` 声明支持。模型用 [提示词里的组件清单](../backend/app/prompts/main/tools.md) 决定引用哪些车次、比较哪个区间、视图顺序、指标并排方式、初始排序和时间条件。以下是一次真实回答里插在两段文字中间的指令。

```html
<!--cards:{"show":["tc_1:0"],"compare":{"from":"南京南","to":"上海虹桥","layout":["after",["earliest","fastest"],"timeline","sort","table","actions"],"after":"12:00","sort":"arrival"}}-->
```

[后端](../backend/app/agent_v2/train_comparison.py) 从本轮 2 至 10 份时刻表中提取同一始发日、同方向、同站对的记录。每趟车都取上车站的开车时刻和下车站的到达时刻，跨午夜保留日偏移。只有站名、缺少区间时刻、站名重复或日期不符时会列出未纳入原因。布局无有效主视图、完全没有可比较时刻或客户端未声明支持时，沿用被引用的时刻表卡片。

[Android](../android/app/src/main/java/org/openrailfanai/app/TrainComparisonCard.kt) 和 [Web](../frontend/src/train-comparison.js) 根据布局逐行渲染，两个指标可并排。拖动时间范围、排序和选车在本地完成，边界时间计入结果。「全部」清除时间筛选。「继续问」把实际选车、乘车日期、站对、时间条件和排序填入输入框。「查票价余票」按上车日发起 `ticket_query`。会话保存原始快照和初始布局，重开时恢复模型给出的条件。

### 模型和客户端验证

通过本地供应商的 `gpt-6.1-sol` 开启思考，走 ORFA 聊天流和本地 GTFS 时刻查询。以下记录来自 2026-12-29 最后一组测试。每条的无标记正文、拼接后的文本事件和最终回答逐字一致。图定快照用于验证比较逻辑，实际开行和实时余票需要另查。

| 问题 | 模型选用的布局或处理 |
|---|---|
| 南京南至上海虹桥，12:00 后出发 | 出发滑块、最早到达与最短用时并排、时间轴、排序、表格、操作 |
| 北京南至上海虹桥，14:00 前到达 | 到达滑块、表格、排序、操作 |
| 想在南京多留一会儿又想早到 | 最早到达与最晚出发并排、时间轴、表格、排序、操作 |
| 北京南至南京南，按经停站数选 | 停站最少、排序、表格、沿途停站、操作 |
| G1、G3、G7 到上海虹桥 | 只引用 G1 和 G7 的子记录，G3 的终点是上海站 |
| 只用文字比较 | 纯正文 |

两份实测比较器保存在 [时间轴样例](../android/app/src/androidTest/assets/comparison-timeline.json) 和 [到达时限样例](../android/app/src/androidTest/assets/comparison-arrival.json)，回放时由测试正文确定插入位置。[后端回归](../backend/tests/test_train_comparison.py)、[Android 操作测试](../android/app/src/androidTest/java/org/openrailfanai/app/ComposeTrainComparisonTest.kt) 和 [Web 消息测试](../frontend/tests/store.ui.test.mjs) 分别覆盖数据绑定、操作回传和消息展示。

### 后续评估

| 验证场景 | 判定条件 |
|---|---|
| 首次回答、重新打开、复制 | 文字与卡片顺序一致，每条记录出现一次，内部标记不可见 |
| 调整最早出发、排序、选车 | 不新增模型调用，结果与同一份工具数据独立计算一致 |
| 缺站、跨日、同城不同站、图定与实时混用 | 不产生虚假的可达关系，能看出缺什么数据 |
| 追问、改写、重新生成 | 新问题引用当前选择，旧消息可重放，其他会话的选择不串入 |
| 同一模型、同一输入重复试验 | 分别记录首段可读时间、首个可操作时间、完整耗时、用量、无效引用数、意外漏卡率和任务完成率 |

先用现有原生组件建立基准。首个原型通过后，再用独立 Android 示例工程对比 OpenUI Compose 和 AndroidX A2UI 的组件复用、状态恢复、构建要求与运行成本。桌面版可以优先沿用同一组数据引用，让运行图、区段地图和票价表共享选中车次。
