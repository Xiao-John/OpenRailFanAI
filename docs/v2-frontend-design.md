# OpenRailFanAI 2.0 前端重构设计书

> **定位**：本文档为 OpenRailFanAI 2.0 前端（以 Android Jetpack Compose 为主战场，WebUI 保持基础同步）的 UI/UX 与工程重构规格说明，由前端负责方直接落地实现，并与后端设计书 [v2-backend-design.md](v2-backend-design.md) 严格对齐接口契约。
>
> **日期**：2026-12-06  
> **约束前提**：完全遵守 [docs/ui-design-boundaries.md](ui-design-boundaries.md) 中的所有硬性边界（44dp+ 最小触控、单次系统安全区消费、不绘制模拟状态栏/导航条、右滑侧栏手势优先级、API Key 遮蔽、记忆开关语义、日期/来源真实性、不因美化放松无障碍与可读性）。

---

## 1. 现状诊断：为什么当前 UI 不够“舒服”？

通过对现有 Android 客户端代码（`MainChatScreen.kt`、`NativeColors.kt`、`ScheduleCard.kt`、`FareCard.kt`、`HistoryScreen.kt`、`MainSettingsScreen.kt`）的审计，不舒服的根源有 4 点：

1. **视觉体系过于生硬**：
   - `NativeColors` 只有 10 个平铺色值，页面充斥 `1dp` 高对比灰边框（`#C5D1E2`）与刺眼纯蓝（`#2563EB`），缺乏现代移动端应有的 **表面层级（Tonal Elevation）** 与留白呼吸感。
   - 全篇使用裸 `BasicText` 手写字号与行高，缺少统一的排版阶梯与表格等宽数字（`tnum`），车次/时刻/票价扫读费力。
2. **对话流阅读节奏差**：
   - 时刻表卡片默认把所有经停站全部展开，一趟普速长途车动辄 25+ 站，直接把对话流撑爆两三屏；
   - 用户气泡、助手正文、工具卡片、操作栏之间的间距和对齐缺少克制的韵律。
3. **缺少现代 Agent 的“过程透明感”**：
   - 升级为多步 Agent 后，用户需要知道“AI 正在帮我把旧号 K285 核验成 V25，再去查 12306 时刻和余票”，而不是盯着一行静态转圈文字干等。
4. **CR 2026 改号后的高频刚需缺入口**：
   - 车迷经常只想一秒查一下“原来的 T109 现在叫什么”或“V25 原来是哪趟车”，走完整对话链路太重。

---

## 2. 视觉与设计系统升级（RailTheme v2）

放弃旧的 10 色扁平方案，建立独立的 **`RailTheme.kt`**（色彩 Token + 排版阶梯 + 圆角/间距规范 + CR 2026 速度等级色标）。

### 2.1 色彩体系（温润、护眼、去硬框线）

| Token | 浅色模式（Daylight Rail） | 深色模式（Night Dispatch） | 用途 |
|---|---|---|---|
| `canvas` | `#F5F6F8` | `#0F1216` | 页面底层背景 |
| `surface` | `#FFFFFF` | `#171C22` | 卡片、输入框、弹层主体 |
| `surfaceVariant` | `#EEF1F5` | `#202730` | 次级胶囊、用户气泡、表格斑马纹 |
| `outlineSubtle` | `#E3E7EE`（0.5–1dp 极淡） | `#2A3340` | 仅用于必要分割，告别满屏粗灰线 |
| `inkPrimary` | `#121826` | `#E8EDF5` | 主文字、大号时刻 |
| `inkSecondary` | `#556275` | `#96A4B8` | 辅助说明、站名副标签 |
| `inkTertiary` | `#8693A6` | `#69778A` | 时间戳、来源注脚、Token 统计 |
| `accent` | `#1D5BD6`（克制高铁蓝） | `#5B93FF`（柔和夜航蓝） | 主按钮、选中态、可点击链接 |
| `accentContainer` | `#EBF2FF` | `#192B4D` | 选中态背景、徽章底色 |
| `positive` | `#14804A` | `#3FD088` | 有票、成功状态 |
| `warning` | `#B8620A` | `#F5A64B` | 少量余票、含模型知识提示、重号提示 |
| `danger` | `#D13B3B` | `#F46B6B` | 错误、删除操作 |

### 2.2 CR 2026 速度等级徽章色标（`TrainTierBadge`）
根据后端 `train_meta.tier` 自动渲染克制、高辨识度的车次徽章（圆角 `8dp`，字重 SemiBold，等宽数字）：

| `tier` | 示例 | 浅色底 / 字 | 深色底 / 字 |
|---|---|---|---|
| `high_speed_x` | `X1` | `#FCEAEA` / `#B42323`（复兴红） | `#3A1B1D` / `#FF8A8A` |
| `high_speed_g` | `G1` | `#EBF2FF` / `#1D5BD6`（高铁蓝） | `#192B4D` / `#7AAEFF` |
| `high_speed_t` / `high_speed_k` | `T109` / `K201` | `#E8F6F8` / `#0E6E7D`（动车青） | `#15333A` / `#5FD1E2` |
| `emu_d` / `intercity_c` / `suburban_s` | `D1` / `C2001` | `#EBF6EE` / `#1E7340`（动集绿） | `#183524` / `#6AD494` |
| `conventional_z` / `n` / `v` | `Z3` / `N3` / `V25` | `#EEF1F5` / `#3D4B5E`（普速墨灰） | `#252D38` / `#C4D0E0` |
| `tourist_y` | `Y701` | `#FDF3E7` / `#A85A0A`（旅游琥珀） | `#382816` / `#F5B762` |

> **改号血统胶囊**：只要 `train_meta.reform_alias != null`，在车次徽章旁紧跟一枚柔和副胶囊（如 `V25` `[原 K285]`），一眼看懂新旧对应。

### 2.3 排版与触控规范
- **字号阶梯**：Hero 时刻 `22sp Bold (tnum)`、页面标题 `17sp SemiBold`、对话正文 `15sp Regular (lineHeight 23sp)`、卡片正文 `13.5sp`、表格与注脚 `12sp (tnum)`。
- **圆角规范**：主卡片 `16dp`、输入栏药丸 `24dp`、按钮与选项行 `12dp`、状态胶囊 `8dp`；所有可点击/可切换组件严格先 `.clip(shape)` 再 `.clickable/.toggleable`，杜绝方角 ripple。
- **触控底线**：所有可交互控件保持 `>= 44dp`（列表行 `>= 48dp`）。

---

## 3. 核心界面与交互重构方案

### 3.1 主对话页（`MainChatScreen`）
1. **顶栏（极简清透）**：
   - 左侧：统一侧栏按钮（汉堡图标），保留主页任意位置右滑 `>= 40dp` 打开侧栏的手势优先级；
   - 中间：当前会话标题（单行省略，点击可轻触重命名或查看会话 Token 统计）；
   - 右侧：新建对话按钮（复用既有“空白会话防重复创建”语义）。
2. **空对话欢迎态**：
   - 轻盈的品牌标识 + 一句简短引导；
   - 3–4 张简洁的可点击示例卡（含新体系示例，如“K285 今天几点开（自动新旧号核验）”、“明天北京南到上海虹桥高铁余票”、“CR400BF-5033 今天交路”），点击仅填入输入框，不直接发送；
   - 一枚轻量快捷入口胶囊：**「新旧车次互查 →」**，直达独立互查页。
3. **助手消息结构（自上而下清晰分层）**：
   1. **Agent 执行轨迹条（`AgentTraceStrip`）**：
      - *生成中*：展开显示简洁的竖向步骤列表，实时响应后端 SSE `tool_call` / `tool_result`：
        - `✓ 新旧车次核验 · K285 → V25（12ms）`
        - `◌ 12306 时刻表 · 正在查询…`
      - *完成后*：自动柔和折叠为一行胶囊（如 `已查 2 项数据源 · 1.8s ⌄`），点击可随时展开核对每一步耗时、状态与来源；
   2. **思考过程折叠块（`ThinkingBlock`）**：仅当服务商返回思考内容时出现，保留用户展开/折叠选择，不被流式刷新重置；
   3. **实时结构化卡片区（`DisplayCardHost`）**：
      - 收到 SSE `display_result` 时**立即增量渲染**，不必等整段文字生成完毕；
      - 卡片与正文共享同一左边界，保留助手头像在顶部对齐；
   4. **Markdown 正文区**：优化段落间距、列表缩进、引用块与表格横向滚动体验；若 `answer_policy` 为 `knowledge` / `mixed`，在卡片/正文下方展示温和的琥珀色徽标「含模型知识，请核实」；
   5. **消息底部操作栏**：保留统一操作区（复制、重新生成、分享、记忆），并附带真实的 Token 用量标签（无则返回不虚构）。
4. **底部悬浮输入区（`FloatingComposer`）**：
   - 柔和浮起的多行输入框 + 右侧发送/停止圆按钮；
   - 输入框下方一行紧凑工具条：左侧为 `+`（展开底部附件面板：拍照/相册/文件，不遮挡消息流）与「思考」滑动开关；
   - 保留已确认的 IME 贴底跟随逻辑（贴底时消息区随输入栏同步上推，非贴底阅读不打断）与覆盖式「回到底部 / 有新内容」小浮动按钮；
   - 严格只消费一次 `WindowInsets.safeDrawing` / `imePadding`。

### 3.2 铁路专属卡片重构（消费 `schema_version: 2`，同时向下兼容 `v1`）

#### 1. 时刻表卡片（`ScheduleCardV2`）
- **Hero 头部**：左侧 `TrainTierBadge`（含 `[原 K285]` 改号标签）+ 日期与口径标签（图定参考/当日实时）；下方左右对称展示 **始发站 + 大号发时** ── `历时胶囊` ── **终到站 + 大号到时**。
- **智能折叠经停表**：
  - 超过 6 站时默认展示「始发 + 重点/查询站 + 终到」，底部提供 `展开全部 N 站 ⌄` 按钮，一键平滑展开完整经停时间轴（到时/发时/停留使用 `tnum` 等宽对齐）；
  - 彻底解决长途车刷屏问题。
- **快捷操作行**：`查余票`（带入已知车次/日期/区间草稿）、`查交路`（仅当 `train_meta.is_emu == true` 且非未来日期展示）、`重查`。

#### 2. 余票与执行票价卡片（`FareCardV2`）
- **头部**：`TrainTierBadge` + 区间 + 发到时刻 + 历时 + 采样时间注脚。
- **席别网格**：每个席别以规整胶囊/网格呈现（席别名称 + 状态色标 `有 / 余5 / 候补 / 无` + 右对齐执行票价 `¥553`）；无票与失败严格区分展示。
- **多车次筛选条**：当一次回复包含多张 `ticket_fare` 卡片（如两站余票列表）时，顶部自动聚合一行**CR 2026 等级筛选胶囊**（全部 / 高速 X·G·T·K / 动集 D / 普速 Z·N·V），纯端侧即时过滤。

#### 3. 动车组交路卡片（`RoutingCardV2`）
- 突出车组编号（如 `CR400BF-5033`）与 `重联` 徽标；
- 顶部横向日期选择胶囊（昨天 / 今天 / 选日期 / 最近记录），点击直接发 `display_action` 零 LLM 刷新；
- 交路记录列表清晰标注“记录时间（非到发时刻）”，点击单趟车次可一键带入时刻查询。

#### 4. 新旧车次对照卡片（`RailCodeAliasCard`，新增）
- 当 Agent 调用 `train_code_lookup` 返回 `rail_code_alias` 卡片时渲染；
- 用直观的 **`旧号  →  新号`** 视觉对照行展示始发终到、生效日期、新速度等级徽章；
- 若 `ambiguous == true`（如重号 `Z61`），顶部给出柔和琥珀色提示「该车次存在新旧重号，请按始发终到区间核对」，每条对照右侧提供快捷按钮 `查时刻`。

### 3.3 独立快捷工具页：「新旧车次互查」（`RailCodeLookupScreen`，新增）
- **入口**：左侧栏功能区（与「记忆」并列，位于对话列表上方）+ 空对话页快捷胶囊。
- **交互（零 LLM，直连 `GET /api/rail-code/lookup`）**：
  - 顶部大号圆角搜索框（自动转大写，输入防抖 `200ms`，支持搜旧号如 `T109`/`1461`、搜新号如 `N3`/`V6061`）；
  - 即时展示结果卡片（`旧号 → 新号`、起讫站、新速度等级色标、生效日期、重号警示）；
  - 每条结果底部提供两个一键动作：**「去问时刻」**、**「去问余票」**（跳回对话页并填入清晰草稿，不强行发送）；
  - 底部一行静默展示对照表版本与数据来源（来自 `GET /api/rail-code/status`）。

### 3.4 侧栏与设置页打磨
- **左侧栏（`HistoryScreen`）**：采用柔和抽屉背景 + 真实右侧圆角裁切；顶部功能区仅放已实现入口（`记忆`、`新旧车次互查`）；历史会话保持单行标题 + `48dp` 高度 + 紧凑圆角操作菜单；底部设置入口固定。
- **设置页（`MainSettingsScreen`）**：分组卡片化（模型供应商 / 对话与思考 / 个人记忆 / 数据词典与新旧车次表 / 软件更新 / 关于），所有枚举用展开选项列表，开关行整行可点可拖并带圆角裁切。

---

## 4. 前端工程改造清单（Android Compose 为主）

### 4.1 数据层与协议升级
| 文件 | 改动要点 |
|---|---|
| `ChatModels.kt` | 新增 `TrainMeta`、`ReformAlias`、`ToolStep`、`RailCodeAliasResult`、`RailCodeAliasDisplay`；`DisplayResultParser` 同时兼容 `schema_version = 1` 与 `2` |
| `ChatRepository.kt` | SSE 解析新增 `tool_call`、`tool_result`、`display_result` 事件；`ensureCapabilities()` 读取 `agent_v2` / `rail_code_lookup_v1`；保留 `display_action` 直调与取消逻辑 |
| `RailCodeRepository.kt`（新增） | 封装 `GET /api/rail-code/lookup` 与 `GET /api/rail-code/status` |
| `ConversationStore.kt` | 持久化每条助手消息的 `toolSteps`、`answerPolicy` 与 `displayResultsJson`（向后兼容旧会话） |

### 4.2 UI 组件与页面重构
| 文件 | 改动要点 |
|---|---|
| `RailTheme.kt`（新增） | 替代裸 `NativeColors.kt`，提供完整浅/深色 Token、排版阶梯、`TrainTierBadge` |
| `AgentTraceStrip.kt`（新增） | 折叠式 Agent 工具执行轨迹组件（流式进行态 + 完成后单行摘要态） |
| `RailCodeAliasCard.kt`（新增） | 新旧车次对照卡片（支持重号警示与一键查时刻） |
| `RailCodeLookupScreen.kt`（新增） | 独立「新旧车次互查」快捷页 |
| `ScheduleCard.kt` / `FareCard.kt` | 升级为 v2 视觉与交互（Hero 行程条、智能折叠经停、多车次等级筛选、改号血统胶囊） |
| `MainChatScreen.kt` | 接入 `RailTheme`、`AgentTraceStrip`、增量卡片渲染、悬浮药丸输入区，保持安全区与 IME 跟随逻辑 |
| `HistoryScreen.kt` / `MainSettingsScreen.kt` / `MainPageNavigation.kt` | 接入新视觉 Token、侧栏挂载「新旧车次互查」路由、设置页分组卡片化 |

### 4.3 WebUI 同步策略
- 本轮重构以 **Android 原生 Compose** 为主交付；
- 浏览器 WebUI（`frontend/src/`）保持轻量同步：更新 `main.js` 消费新的 SSE 事件（`tool_call`/`tool_result`/`display_result`）与 `schema_version: 2` 卡片渲染，确保桌面调试与浏览器访问同样可用。

---

## 5. 前后端并行开发与联调策略

1. **前端不阻塞等待后端**：
   - 前端先基于 §5 契约在本地构建 **Mock SSE 夹具与 Fake `RailCodeRepository`**，直接完成视觉系统、Agent 轨迹条、v2 卡片、新旧号互查页的开发与预览。
2. **联调切换零成本**：
   - GPT 完成后端后，只需启动新后端并在 `GET /api/sessions` 返回 `agent_v2` + `rail_code_lookup_v1` + `display_schema_v2`，前端自动无缝切换至真实流式 Agent 与实时新旧号互查。
3. **前端验收检查表**：
   - 浅色 / 深色模式视觉层级、文字对比度、卡片呼吸感均无硬边框堆砌感；
   - 流式生成中实时展示工具轨迹 + 增量卡片，完成后自动优雅折叠；
   - 长途车次（20+ 站）默认折叠不刷屏，点击顺滑展开；
   - 新旧车次互查页零延迟响应，重号（如 `Z61`）清晰区分，一键带入对话草稿；
   - 严格通过 `docs/ui-design-boundaries.md` 红线核验（44dp 触控、单次安全区、IME 贴底跟随、右滑侧栏手势、无方角 ripple、无模拟状态栏）。


## 后端契约补充引用（2026-12-06）

HTTP/SSE 的事件因果顺序、card_id 去重、done.error 类型、最终快照替换、usage_available 与能力探测，以 [后端设计书 §7.5](v2-backend-design.md#75-http--sse-完整契约) 为唯一详细定义。工具步骤允许与真实思考跨轮交错；done 只出现一次。第二阶段未配置时，T/K 的徽章按后端业务日期分类结果显示。
