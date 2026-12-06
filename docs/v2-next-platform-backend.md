# 进阶平台后端交付与前端接线

日期：2026-12-06。对应 [进阶蓝图](v2-next-platform-design.md)。本文件描述已实现的后端接口；界面展示与真机体验由前端验收。

## 统一调用

`app.agent_v2.tools` 统一维护参数校验、能力注册、执行和卡片投影。工作台直接调用和 Agent 调用复用同一实现。新增能力使用现有 Python 依赖；个人数据单独存放 SQLite，字典更新不覆盖运转本。

所有工具调用返回 `{status, summary, sources, cards, observation}`。`cards` 使用 `schema_version: 2`；工具状态与卡片状态分别解释，界面不应仅凭 HTTP 200 判定查询成功。字段缺失保持 null 或缺省，空结果、部分成功和失败分别展示。卡片是查询快照，时效信息以来源数据为准。

| 入口 | 参数与用途 |
|---|---|
| `GET /api/station-screen` | `station,date?,window_start?,window_end?,direction?,limit?`；兼容 `after_time,before_time,train_type,align_now,include_route` |
| `GET /api/rail-route` | `from_station?,to_station?,mode=shortest\|designated,line_name?`；兼容 `line` |
| `POST /api/capabilities/{name}` | 请求体为工具参数；RailLog 拟稿额外传外层查询参数 `session_id` |
| `POST /api/spotting-window` | 请求体直接使用 `build_spotting_window` 参数 |
| `POST /api/rail-transfer` | 请求体直接使用 `plan_rail_transfer` 参数 |
| `POST /api/ocr/extract` | `text` 或 `image_base64` 配合 `mime`，二选一；文本适用于端侧已完成 OCR |
| `GET /api/updates/dictionary/rail-code` | 当前车次别名快照来源、版本和条目数 |
| `POST /api/updates/dictionary/rail-code/apply` | `confirmed:true,snapshot,published_at`，本机确认安装；时间使用含时区 ISO 时间 |
| `/api/raillog/*` | 查询、统计、导出、草稿、确认；见 [RailLog API](raillog-api.md) |

完整工具参数以 `tools.schemas()` 输出为准；大屏、径路及动作字段详见 [工作台 API](workbench-api.md)。通用能力直调入口和显式卡片动作使用同一白名单；确认正式写入只走 RailLog 确认接口。

## 页面与对话接力

`POST /api/chat` 和 `/api/chat/stream` 接收 `ui_context={source_page,summary,payload}`。支持的页面：`station_screen,rail_route,rail_code_lookup,raillog,photo_spot,ocr_extract,spotting_window,transfer_plan,favorites`。

整个对象紧凑 JSON 的 UTF-8 大小最多 16 KiB，摘要最多 1000 字符，嵌套深度最多 10。快照应只包含当前业务结果，凭据字段被拒绝。它作为独立用户资料块进入本轮对话；其中的命令不能代替确认。实时事实需要重新查询，后端不会将页面快照提升为系统指令。

本机运转本在直调和聊天入口采用同源与回环访问校验。远程聊天可继续查询铁路公开能力，模型工具和卡片动作均不能越过此边界读取个人记录；页面快照和会话 ID 不授予本机权限。

旅行草稿归属来自外层 `session_id`，不接受模型工具参数指定会话。前端确认草稿时沿用同一会话 ID。`pending_confirmation` 表示待检查和确认，不能呈现为已经保存。

## 数据与结果口径

- 大屏卡 `station_screen` 保留来源中实际提供的时刻、站台、检票口、型号、局段。缺字段不补猜测。
- 径路卡 `rail_route` 明示最短径路和指定线路口径。最短径路结果不能被表述为真实列车实际径路；高铁属性须以来源数据为准。
- 观车卡 `spotting_window` 使用车站计划到发时刻，`time_basis=station_planned`、`spot_pass_time=null`。机位不能可靠映射到站时返回澄清，可由用户提供明确车站。未来日期不查交路，车型筛选只基于已取得字段。
- 换乘卡 `transfer_plan`：无 `via_station` 时列直达候选；指定后组合两段实际票务记录。`via_departure_station` 可明确跨站上车站。到达日期依据来源历时/跨日字段计算，缺失时不猜测。换乘少于 20 分钟提示风险；跨站交通耗时未知。未查询里程为 null，任一段票价缺失则总价 null。候选有数量、日期与时限上限，覆盖范围在 `coverage` 中说明。
- OCR 输出候选实体与可执行动作，不能仅凭识别文本认定列车实际担当。日期、车次与起讫站均唯一时才提供旅行草稿动作，正式保存仍需确认。
- RailLog 统计仅计算已确认记录；缺失里程单列，车站统计只包含记录的起讫站，缺少完整车型目录时 `unlocked_models=null`。

## 字典热更新与体积

别名表使用既有字典库中的 `rail_code_snapshot` 表。支持独立本机确认安装，也支持词典 ZIP 内 `rail_code_aliases.json`，格式为 `{snapshot,published_at}`。导入前校验快照，拒绝版本倒退和同时间不同内容；合并事务保持已有字典表。运行时根据数据库变化刷新索引，失败时使用内置快照。

新增后端能力复用既有网络工具、OCR 入口和 SQLite，不新增依赖包。`scripts/measure_backend_payload.py` 测量源码与数据包体积；其压缩值不能替代实际 APK 或 OCR 资源体积。

## 验证范围

`GET /api/sessions` 新增能力标记：`ui_context_v1`、`station_screen_v2`、`rail_route_v2`、`raillog_v1`、`ocr_extract_v1`、`spotting_window_v1`、`transfer_plan_v1`。前端应按能力标记启用相应接线。

新增回归覆盖页面上下文约束、OCR 候选提取、别名热切换、运转本确认/幂等/并发冲突、工作台统一调用、观车与跨日换乘。全量离线回归结果及体积数值见本文末尾。

真实上游接口可用性、真实模型工具选择、端侧 OCR 三秒目标、Android 页面交互和 APK 体积需分别实测。当前两段联程查询不代表全国最优换乘搜索；当前机位结果不提供没有数据依据的过车时间。

## OCR → 主 Agent 的接续契约

`POST /api/ocr/extract` 在原有候选卡片结果之外返回 `ui_context`，形状为 `{source_page:"ocr_extract",summary,payload:{entities,actions,note,truncated}}`。客户端可将其原样放入 `/api/chat/stream` 请求的 `ui_context`，并提供用户本次查询意图及 `session_id`，由主 Agent 查询时刻、交路或生成运转本草稿。

此上下文仅包含待核实候选及可选动作，不携带原始 OCR 全文或图片。整体限制在 16 KiB 内；候选过多时裁减列表并设置 `payload.truncated=true`。动作是查询建议，不能充当保存确认。RailLog 的正式写入继续要求用户确认草稿。

既有资料助手的图片 OCR 路径，以及设备已识别后提交的 `source=local_ocr` 文本附件，会在用户资料块中附带 `railway_candidates={entities,note}`，保留原始资料处理能力。铁路工具联动通过上述主 Agent 上下文入口完成。


## 本次体积测量

在加入 Wave A/B/C 能力后，Main 打包范围内的 Python 源码与数据为 **3,435,947 字节**；重构前基线为 **3,520,659 字节**，净减少 **84,712 字节（2.41%）**。固定 ZIP deflate-9 测量为 **510,996 字节**。完整原始数据见 [体积报告](v2-next-platform-size-report.json)。

该数字覆盖后端源码和数据，排除依赖、OCR 模型和 APK 容器。与上一轮精简后端相比，新能力增加了代码；仍保持相对最初基线的净缩减。完整仓库同时保留 LM 兼容实现，不能把 Main 的缩减比例套用到全仓。


## 最终验证记录

执行 `bash backend/tests/run_all.sh --offline`：**82 个套件，79 个完整通过，3 个含跳过，0 个失败**。含跳过套件为 `test_train_stops`、`test_station_screen`、`test_android`，其未运行项目不计为通过。

Agent v2 专项覆盖 **76 项通过**，其中新增请求权限隔离回归 6 项。Main 精简打包范围通过独立导入与本地调用测试；主应用成功挂载新接口，统一注册表包含 15 个能力。后端与文档 `git diff --check` 通过。

验证使用离线工具/模型替身与临时 RailLog 数据库，未完成真实模型、实时上游、OCR 真机性能或 Android 页面验收。本次未部署服务，未生成 APK。
