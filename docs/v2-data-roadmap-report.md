# OpenRailFanAI 2.0 未完成数据工程与平台补齐报告

> 统计日期：2026-12-07（基于 `v2.0.1` 代码库与 `backend/data/dict.db` 实测快照）

本文档汇总当前已有前端入口或设计规划、但受限于**数据源覆盖、离线图构建或跨端界面工作量**尚未彻底兑现的大型工程项，供后续按优先级分批攻坚。

---

## 1. 铁路最短径路与全国铁路网图引擎（P0 · 最高优先级）

### 现状与瓶颈
- **强依赖外部 800KB 网页**：[rail_line.py](../backend/app/tools/rail_line.py) 每次查询最短径路 / 指定径路均实时请求黄河铁道网（`jprailfan.com/tools/dert/index.php`），单页约 800KB，境外链路慢、易超时，且 HTML 结构变动或站名表不全时直接失败。
- **本地线路与车站档案几乎为空**：实测 `backend/data/dict.db`（19 MB）表行数：
  - `g_stop`（GTFS 车站）：**5,386 行**
  - `g_trip`（GTFS 车次）：**14,674 行**
  - `g_stop_time`（GTFS 逐站时刻与累计里程）：**131,247 行**
  - `line_master`（线路汇总）：**758 行**
  - `line_station`（线路逐站里程）：**仅 34 行**
  - `station_profile`（车站电报码/TMIS/接算站档案）：**仅 1 行**

### 落地建议
1. **本地 GTFS 图论最短路引擎（立即可做，零外部依赖）**：
   - 从 `dict.db` 的 `g_stop_time` 提取所有相邻经停站对 `(stop_a, stop_b, delta_km, train_tier)`，在内存或 `dict.db` 预计算表 `rail_graph_edge` 中构建全国 **5,386 站**的加权邻接图。
   - 使用纯 Python `heapq` 实现 **Dijkstra 最短里程径路**，并按高速（X/G/D/C）与既有线（Z/T/K/N/V）分别打权，支持「高铁优先 / 既有线优先 / 最短里程」三模式，耗时从 5–15 秒降至 **< 30ms**，完全离线可用。
   - 黄河铁道网保留为可选在线补充源（用于获取正式线路名称与客运运价里程口径），并在卡片来源中如实区分「GTFS 邻接图推算」与「黄河铁道网客运里程表」。
2. **补全 `line_station` 与 `station_profile`**：
   - 通过 `scripts/mirror_dict.py` 增量同步全国主要干线逐站表与车站电报码/TMIS 档案，随词典热更新机制下发，避免在运行时逐站在线爬取。

---

## 2. CR 2026 新旧车次全量对照库（P0）

### 现状与瓶颈
- [aliases.json](../backend/app/rail_code/snapshots/aliases.json) 当前体积 **69 KB（1,643 行）**，仅收录首批样本与一期重点车次对照。
- 遇到未收录的历史普速/动车车次，仅能依赖前缀规则推断速度等级，无法给出确切的新旧车次映射与复用冲突预警。

### 落地建议
1. 建立可重复执行的快照导入管线（复用/扩展 `scripts/import_12306_phase1_aliases.py`），按调图批次（2026 一期、二期及后续日常调图）全量导入新旧车次、径路起讫站、生效日期与复用车次标记。
2. 将全量对照表纳入词典更新包（`dict.db` 或独立 versioned snapshot），支持应用内通过「词典更新」热升级，无需为每次调图重新发 APK。

---

## 3. 拍车机位库与标注复核数据工程（P1）

### 现状与瓶颈
- 当前 `dict.db` 中机位数据分布：
  - `photo_spot_seed`（原始种子）：**2,562 行**
  - `photo_spot_doc`（已结构化攻略）：**810 行**
  - `photo_annotation_doc`（已复核标注）：**60 行**
  - `photo_annotation_issue`（待处理争议）：**130 行**
- 约 68% 的种子机位尚未完成结构化整理，已结构化的 810 份攻略中仅约 7.4% 完成人工/Agent 标注复核；前端卡片需大量展示「尚未复核」提示。

### 落地建议
1. 按热门线路（京沪、京广、沪昆、成渝、京哈）分批清理 `photo_annotation_issue` 中的 130 条争议，并推进剩余种子机位经纬度、朝向（顺逆光时段）、安全合规提示与交通方式的批量补齐。
2. 结合 `spotting_window`（拍车过车窗口）工具，将机位经纬度与附近车站/区间绑定，实现「选机位 → 自动算出顺光时段内经过的高铁/普速车次」。

---

## 4. iOS 端离线词典 `dict.db` 分发机制（P1）

### 现状与瓶颈
- Android 正式版通过本地 `build.sh -PincludeDict=true` 将 19 MB 的 `backend/data/dict.db` 打进 APK assets。
- iOS `.ipa` 由 GitHub Actions 云端构建，因 `backend/data/dict.db` 在 `.gitignore` 中，云端构建出的 `OpenRailFanAI-*-ios-unsigned.ipa`（18 MB）内不含 `dict.db`，导致 iOS 端离线里程、本地机位库、GTFS 时刻回退均处于空库状态。

### 落地建议
1. **方式 A（推荐，复用现有热更新）**：在 GitHub Release（或独立 `dict-latest` Release）托管带 SHA-256 校验的 `dict.db.gz`，iOS/Android 首次联网时由后端更新器自动拉取解压到应用沙盒目录。
2. **方式 B（构建期拉取）**：在 `.github/workflows/ios-ipa.yml` 中增加一步从固定 Release 下载已校验的 `dict.db` 并打包进 `ios/build/Resources/dict/dict.db`。

---

## 5. WebUI / iOS 端 2.0 界面能力对齐（P1）

### 现状与瓶颈
- Android 2.0.1 已完整落地三栏工作台、助手与人格设置页（含头像裁剪器、`personality.md` 编辑器）、个人记忆 v2 管理页、多车次票价单卡聚合比价表 + 全屏比价。
- WebUI（同时也是 iOS `.ipa` 的 `WKWebView` 界面）目前仅接入了聊天卡片渲染、记忆草稿确认与 `memory_mode` / `assistant_profile` SSE 元数据，尚未提供上述独立管理页面与票价聚合比价 UI。

### 落地建议
1. 在 `frontend/` 中补齐 **助手与人格抽屉/弹窗**（调用 `/api/assistant/*` 与 `/api/assistant/personality`）与 **个人记忆 v2 管理面板**（调用 `/api/memory/v2/*`）。
2. 将 Android `FareResultList` 的单卡聚合比价表移植到 `frontend/src/main.js`，同步改善桌面浏览器与 iOS `.ipa` 的多车次比价体验。
3. 在工具箱中补充「拍车过车窗口」与「联程换乘规划」两个零 LLM 直查入口（当前仅对话 Agent 可调用）。

---

## 附：本次已随手打通的小项
- **Android「拍车识车 / 识票」实体弹窗**：已将 [OcrEntitySheet.kt](../android/app/src/main/java/org/openrailfanai/app/OcrEntitySheet.kt) 接入 [MainComposeActivity.kt](../android/app/src/main/java/org/openrailfanai/app/MainComposeActivity.kt)，从工具箱或运转本拍照后自动运行端侧 PaddleOCR 并弹出铁路实体快捷面板（一键查交路 / 查时刻 / 新旧车次对照 / 记入运转本 / 发给叶芃），同时保留聊天页原有拍照附件不自动改写草稿的交互边界。
