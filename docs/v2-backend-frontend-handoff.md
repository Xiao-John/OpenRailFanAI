# 后端 v2 接口接续说明

日期：2026-12-06。本文记录后端接线与前端只读核对结果；前端由另一聊天实施，所列观察对应核对当时的工作区。

完整传输契约以 [后端设计书 §7.5](v2-backend-design.md#75-http--sse-完整契约) 为准。

## 接线

- Main 的 `/api/chat` 与 `/api/chat/stream` 连接 `agent_v2.runtime`；非流式返回最终 `done` 对象去掉 `type`。
- Main `/api/sessions` 声明 `ticket_fare_availability_v1`、`agent_v2`、`rail_code_lookup_v1`、`display_schema_v2`。
- `error` 是过程事件；`done` 是唯一终止事件。`done.error` 为字符串或 null，分类由 `error_category` 给出。
- 卡片增量按 `card_id` 更新。`done.display_results` 是最终完整快照，包括合法的空数组，应整体替换增量集合。
- `done.answer` 是最终完整正文，可覆盖收到的正文增量。`thinking` 是真实思考增量，兼容旧 `think` 事件。
- 工具步骤按 `call_id` 合并，开始时 `running`，结果状态为 `ok / empty / error`。每次调用内部保证调用、结果、卡片的顺序；多个调用可交错。
- 关闭连接会取消等待中的模型和工具任务；停止前取得的卡片可由前端按当前会话状态保存。

## 前端只读核对记录

核对时 Android 已在增加 `ToolStep`、v2 卡片类型及新能力探测。以下接续项应在前端改动完成后复核：

1. `ChatRepository` 的增量卡片当时采用 append，需要按 `card_id` 替换同一张卡片。
2. `done.display_results = []` 当时回退至旧增量集合，应接受空快照。
3. `done.answer` 当时没有覆盖正文累积器。
4. `MainComposeActivity` 当时尚未向状态机传入 `toolStep / displayCard`；应联通事件、状态、渲染及历史持久化。
5. `main.js` 当时仍使用旧事件分支，`display-result.js` 仅接收 schema v1；浏览器需要同步新事件与 v2 卡片。
6. 机位兼容依赖 `intent = photo_spot` 和查询范围；后端按已执行工具产生该兼容字段，前端继续按实际响应处理机位结果。

## 验证建议

使用同一组固定事件检查：两个并发工具交错完成；卡片在 done 前出现；相同 card_id 更新；done 空快照；error 后 done 保留已有卡片；停止后旧请求不能覆盖新会话；正文与真实思考分别保存。外观验收继续使用项目现有原生与浏览器流程。
