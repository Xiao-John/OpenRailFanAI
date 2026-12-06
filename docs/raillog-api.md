# RailLog 本地接口（Wave B）

旅行记录和收藏存于 `Settings.raillog_path` 指定的 SQLite 文件，默认放在词典数据库同目录的 `raillog.db`。无账户、设备本地单一所有者；会话标识用于隔离待确认草稿，已确认记录由本机各会话共享。SQLite schema version 为 2（首次打开时事务迁移 v1 并构建查询索引；JSON 导出 schema 仍为 1），公里使用十进制文本存储。接口统一要求来自本机和同源页面。

## 查询、统计和导出

| 接口 | 参数与返回 |
|---|---|
| `GET /api/raillog/entries` 或 `/query` | `collection=entries|favorites`、`filter_date`、`filter_train`、`filter_station`、`filter_emu`、`limit=1..100`、`offset>=0`；返回 `{collection,total,items,offset,limit}` |
| `GET /api/raillog/favorites` | 收藏列表，支持相同分页参数 |
| `GET /api/raillog/stats` | `group_by=year|emu_model|station|line`；总计、分组、已知和缺失里程条数、车站数、已记录车组数 |
| `GET /api/raillog/export` | `format=json|csv`；JSON 完整导出旅行记录与收藏；CSV 通过 `collection` 选择一种记录 |

`filter_date` 为精确 ISO 日期，车次和车组为精确匹配，车站仅匹配已记录的起讫站。未记录经由站不算打卡。统计的 `mileage_km` 是字符串，`mileage_missing_count` 表示缺少里程的记录；缺失值不会估算。按车站分组时同一行程可出现在两个端点组，`station_group_overlap=true`，组里程不能相加当总里程。`emu_model` 必须明确记录，不从车组号猜测；完整车型目录未接入，因此 `unlocked_models=null`、`model_catalog_complete=false`。CSV 对公式开头的文本加单引号，JSON 保留原文，适合无损备份。

## 统一新增、编辑、删除确认

所有记录的新增、编辑、删除共用两步接口。旅行记录字段为 `date,train_code,from_station,to_station,emu_no,emu_model,mileage_km,line,notes`；新增必须提供前四项。日期须 `YYYY-MM-DD`，里程非负、最多三位小数、最大 1000000 公里，缺少里程可省略或传 null。

1. `POST /api/raillog/drafts`：`{session_id,operation,entry_id?,fields:{...}}`。
   - `operation=create|update|delete|favorite_add|favorite_update|favorite_delete`。
   - 编辑和删除必须提供 `entry_id`。编辑 fields 可只包含变更，草稿返回完整合并字段。删除 fields 为空。
   - 收藏字段 `kind,target,label,notes`，新增必须提供 kind 和 target。kind/target 是本机自定义收藏类型及对象，不触发外部跳转或读取。
   - 返回 `{draft_id,operation,entry_id,fields,status:"pending_confirmation",editable_fields}`。草稿 ID 随机生成。
2. 用户核对并编辑卡片后，`POST /api/raillog/drafts/{draft_id}/confirm`：`{session_id,confirmed:true,edits:{...}}`。
   - session_id 必须与草稿创建相同；来自聊天的草稿使用 ChatRequest.session_id。
   - confirmed 必须为 JSON 布尔 true。日期、里程及全部编辑字段重新校验。
   - 新增和编辑返回 `{status:"saved",record:{...}}`；删除返回 `{status:"deleted",id}`。
   - 重复确认同一草稿返回第一次结果，后续 edits 不再生效；如需再次修改，创建新编辑草稿。
   - 草稿创建后记录被修改或删除，确认返回 409，须重新创建草稿。

草稿是持久化的待确认请求，仅确认事务会修改正式记录。错误：422 参数无效、404 草稿不属于当前会话或记录不存在、409 记录版本冲突、403 非本机/不同源请求。

## Agent 契约

注册 `raillog_query`、`raillog_stats`、`raillog_propose_entry`；第三个工具采用扁平字段（operation、entry_id 及记录字段），内部调用相同存储服务。会话标识由运行时可信上下文注入。Agent 不具备确认接口。

卡片形状固定为 `{schema_version:2,kind:"raillog_summary"|"raillog_draft",status:"success"|"pending_confirmation",data:{...}}`，运行时补 card_id；data 分别为查询/统计原始结果或上述草稿结果。前端应使用 data.fields、data.editable_fields 渲染编辑区，并在用户确认时调用确认 API。查询结果只代表本机用户已确认保存的记录。
