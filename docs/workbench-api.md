# 可视化工作台共享能力接口

2026-12-06。UI 直调、卡片动作和 Agent 工具使用同一份参数校验、工具执行及卡片投影。

## HTTP 入口

| 方法与路径 | 参数 |
|---|---|
| `GET /api/station-screen` | 必填 `station`；可选 `date`、`window_start`、`window_end`、`direction=all/departure/arrival`、`limit=1..100`、`train_type`、`align_now`、`include_route` |
| `GET /api/rail-route` | `mode=shortest/designated`（默认 shortest）；`from_station`、`to_station`；指定线路用 `line_name` |
| `POST /api/spotting-window` | JSON 为 `build_spotting_window` 的参数 |
| `POST /api/rail-transfer` | JSON 为 `plan_rail_transfer` 的参数 |
| `POST /api/capabilities/{name}` | JSON 为指定已注册能力的参数；确认入库操作不在注册表中 |

大屏兼容旧参数 `after_time/before_time`，与 `window_start/window_end` 同时提供时必须一致。窗口使用北京时间 `HH:MM`；结束可为 `24:00`，须晚于开始。跨日窗口请分别查询业务日期。径路兼容 `high_speed_shortest/designated_line` 及 `line`；同义参数规范化后产生同一调用指纹。

参数错误返回 HTTP 422。数据源失败返回 HTTP 200 与显式 `status=error`。所有入口都不调用模型，执行预算最多 90 秒；复合查询与原子查询共享请求级数据源并发上限 4。

响应统一为：

```json
{
  "status": "ok",
  "summary": "查询摘要",
  "sources": ["来源"],
  "cards": [{"schema_version": 2, "kind": "station_screen", "status": "success"}],
  "observation": {"status": "ok", "partial": false, "results": []}
}
```

工具状态是 `ok/empty/error`；卡片状态使用 `success/partial/empty/failed`，各专用卡片可增加其明确声明的状态。`cards` 与聊天中的 `display_result.card` 内容一致，聊天运行时另附 `card_id`。`observation` 保留来源、采样时间与集合完整性，供带上下文追问使用。

## station_screen 卡片

包含 `station/station_code/date/direction/window_start/window_end/rows`，以及 `total/shown/truncated/count_departure/count_arrival/filters/fetched_at/sources/note/errors/time_semantics`。

每行保留原大屏字段并增加 `train_code/train_meta/time/check_in_gate`。原字段包括 `direction`（始发 departure、经停 through、终到 arrival）、`arrive_time/depart_time/platform/rolling_stock/bureau` 等。缺失检票口为 null，不由站台号推导。唯一且已生效的新旧号对照显示在 `train_meta.reform_alias`。

`direction=all` 合并真实出发与到达结果，对经停车去重；不把旧接口附带的三条到达样例冒充完整到达屏。任一方向被截断时，合并 `total=null`，同时保留分别计数与 `truncated=true`。部分方向失败时保留成功行和 `errors`。大屏空数组保留原始三义歧义说明，不推断当日无车。时刻是计划到发时刻，站台和检票信息以现场为准。

## rail_route 卡片

包含 `mode=shortest/designated`、`mode_label`、`mileage_basis=passenger_tariff_route`、`from_station/to_station/line_name/lines/nodes/total_km/total_km_confident` 及来源、备注、错误。

节点字段为 `index/station/telecode/line/segment_km/cumulative_km/cumulative_confirmed/settlement_station/raw_mileage`。未知接算站标志和未知里程为 null。仅站序来源可渲染节点，但不生成区间里程。无来源确认的累计值不自动当作完整总里程；最短径路与指定线路的结果明确区分。

## 零模型卡片动作

兼容既有 `train_schedule/train_schedule_batch/emu_routing`，新增：

```json
{"kind":"ticket_fare","train_code":"G1","date":"2026-12-06","from_station":"北京南","to_station":"上海虹桥"}
```

默认只刷新余票；可指定 `operation=both/fare` 和 `fare_basis`。动作强制产生新的余票快照，跳过工具结果缓存。缺少实际乘车区间返回参数错误。

`kind=station_screen` 和 `kind=rail_route` 使用对应查询参数。所有注册的读取及拟稿能力也支持显式信封（与 OCR 结果动作一致）：

```json
{"tool":"train_code_lookup","arguments":{"q":"K285"},"label":"核验新旧号"}
```

能力名称必须已注册。Agent 与该信封都不能调用正式入库确认接口。

`transfer_plan` 的每个 `items[].legs[]` 和已查到的 `partial_legs[]` 提供 `raillog_action`：

```json
{"tool":"raillog_propose_entry","arguments":{"operation":"create","date":"2026-12-06","train_code":"G1","from_station":"北京南","to_station":"上海虹桥"},"label":"生成运转记录草稿"}
```

动作使用本程的实际乘车日期、车次与起讫站；跨午夜接续使用后程日期，跨站换乘使用后程上车站。未知里程不写入参数。点击后以当前会话调用拟稿能力，用户核对草稿后再确认入库。

## 本机运转本边界

通用能力入口中的所有 `raillog_*` 调用执行同一套本机、同源检查。拟稿必须通过外层查询参数 `session_id` 提供会话标识，例如 `POST /api/capabilities/raillog_propose_entry?session_id=...`。工具参数中不接受 `session_id` 或 owner，正式确认仍走 `/api/raillog/drafts/{id}/confirm`。
