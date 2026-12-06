# OpenRailFanAI 2.0 视觉语言 “Signal”

> 目标：功能不变，彻底换掉“能用但不好看”的观感。不背历史包袱，但遵守 [UI design boundaries](ui-design-boundaries.md) 的全部硬性要求。

## 设计原则

1. **层次靠色阶与留白，不靠线框。** 页面 `canvas`（浅灰）上放白色 `surface` 卡片，卡片用极轻阴影（深色模式改为 0.75dp 发丝描边）。卡片内部尽量不用 1dp 灰线分隔，改用 12–16dp 间距、`surfaceVariant` 色块或 `RailDivider`（仅长列表）。
2. **一种语汇。** 所有界面只用 [RailUi.kt](../android/app/src/main/java/org/openrailfanai/app/RailUi.kt) 的组件：`RailCard` / `RailCardHeader` / `RailIconTile` / `RailButton` / `RailIconButton` / `RailChip` / `RailStatusPill` / `RailTextField` / `RailListRow` / `RailTopBar` / `RailLargeTitle` / `RailSectionHeader` / `RailEmptyState` / `RailStat` / `RailDivider`。不再手写 `background+border+clip+clickable` 的一次性卡片。
3. **信号色有语义。** `RailTone`：ACCENT（品牌/主操作）、POSITIVE（有票/成功/已记录）、WARNING（换乘紧/改号/需核实）、DANGER（失败/无票/删除）、INFO（站台/车型等客观信息）、VIOLET（AI/Agent 相关）、NEUTRAL。同一含义全应用统一。
4. **数字是主角。** 时刻、票价、里程、车次一律 `tnum`；关键时刻用 `heroTimeStyle`（24sp Bold），次要信息 `captionStyle`。
5. **图标统一 Lucide 0.468.0，描边 1.75。** 不用字符或 emoji 当图标（`→` 作为文本中的路线连接符可保留；`✓ ◌ ○ ⇄` 这类控件符号必须换成图标）。可用名称见 [RailIcon.kt](../android/app/src/main/java/org/openrailfanai/app/RailIcon.kt)。
6. **克制的动效。** 只用短促过渡（≤220ms）：按压缩放 `railPressScale`、展开 `RailReveal`、颜色渐变。禁止循环/装饰动画（含旋转 loading）。

## Token 速查（`RailTheme`）

| 类别 | Token |
|---|---|
| 面 | `canvas` `surface` `surfaceVariant` `surfaceSunken` `surfaceRaised` `scrim` |
| 线 | `outlineSubtle` `outlineStrong` |
| 字 | `inkPrimary` `inkSecondary` `inkTertiary` `onAccent` |
| 品牌 | `accent` `accentStrong` `accentFill` `accentContainer` `accentOnContainer` |
| 信号 | `positive/Container` `warning/Container` `danger/Container` `info/Container` `violet/Container` |
| 形状 | `cardRadius 20` `tileRadius 14` `controlRadius 14` `badgeRadius 8` `composerRadius 26` `sheetRadius 28` |
| 间距 | `gutter 16`，`space1..6` = 4/8/12/16/20/24 |
| 字体 | `displayStyle 28` `headlineStyle 20` `titleStyle 17` `bodyStyle 15.5` `cardBodyStyle 14` `labelStyle 13.5` `captionStyle 12.5` `overlineStyle 12` `heroTimeStyle 24` `tabularStyle` |

## 版式

- 页面左右边距 16dp；卡片间距 12dp；卡片内边距 16dp；卡片内分组间距 12–14dp。
- Tab 页顶部用 `RailLargeTitle`（大标题 + 一行说明）；二级页用 `RailTopBar`（返回 + 标题 + 操作）。
- 卡片头统一 `RailCardHeader(icon tile 36dp + 标题 + 副标题 + trailing)`。
- 主操作 `RailButton(PRIMARY)` 每屏最多一个；次级 `TONAL`；弱操作 `GHOST`；删除 `DANGER`。
- 筛选用 `RailChip`（选中为墨色实心，未选为 surfaceVariant），横向排列可滚动。
- 底部弹层：顶部 28dp 圆角、36×4dp 拖拽条、`scrim` 遮罩；内容区 16–20dp 内边距。

## 硬性约束（来自 ui-design-boundaries，不可放松）

- 所有可点元素触控 ≥44dp（列表行 ≥48dp），`clip(shape)` 在 `clickable` 之前。
- 系统安全区只在外层消费一次（`WindowInsets.safeDrawing` + `imePadding()`），子页面 `applySystemInsets=false`；不画模拟状态栏/手势条。
- 保留所有 `testTag`、`contentDescription`、`Role`、语义状态；保留所有功能、回调与文案语义（日期/来源/empty vs failed 的区分、“含模型知识，请核实”、密钥遮蔽、记忆 opt-in）。
- 回复操作区（复制/重新生成/分享/记忆）每条助手回复一次；回到底部为小浮动按钮；思考开关仍在输入框下方左侧。
