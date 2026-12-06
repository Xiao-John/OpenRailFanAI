# 叶芃前端接入交接

后端接口与提示词已实现，2026-12-06。客户端按本文接入，并依据交互设计完成界面与设备验收。

## 阅读顺序

1. [personality.md 与名称专用接口](personality-frontend-handoff.md)：本次 Markdown 编辑器、版本冲突与人格生效接入。
2. [身份、记忆与行动交互](yepeng-interaction-design.md)：设置流程、即时反馈、历史身份与错误处理。
3. [助手档案 API](assistant-profile-api.md)：字段、上传限制、修订冲突与状态码。
4. [记忆 v2 API](v2-memory-api.md)：记忆开关、检索、草稿确认及过期回执。
5. [提示词组织](prompt-organization.md)：职责文件、版本清单与开发者调试。
6. [新 Logo 交接](v2-logo-handoff.md)：原件与平台资源。

## 档案接入

启动或进入助手资料页调用 `GET /api/assistant`，保存完整返回值：

```json
{"id":"default","name":"叶芃","revision":0,"avatar":{"kind":"logo","url":"/assets/brand/new-logo-original.png"}}
```

默认形象采用新 Logo；Android 使用 `R.drawable.brand_logo`，Web 使用返回 URL。`avatar.kind=custom` 时从当前后端地址读取返回的头像 URL。默认档案可以在加载前展示；编辑提交须先取得真实 revision。

保存名字，调用 `PATCH /api/assistant/name`：

```json
{"name":"小芃","expected_revision":0,"confirmed":true}
```

选择、预览并确认头像后，调用 `PUT /api/assistant/avatar`，提交 `image_base64`（纯 Base64，不带 data URL 前缀）、`mime`、`expected_revision` 和 `confirmed:true`。支持 PNG/JPEG/WebP，最多 2 MiB、400 万像素。成功以完整响应替换当前档案；下一次修改使用响应中的 revision。

名称与头像分别保存，界面明确显示各自保存结果。仅恢复头像用 `DELETE /api/assistant/avatar`；恢复名字和头像用 `POST /api/assistant/reset`，两者均提交当前 expected_revision 和 confirmed:true。409 时保留用户草稿、重新取档案并让用户核对；超时先读取当前状态确认是否已保存。

档案全局共用。名字变更也更新头像 URL 的 revision；丢弃旧请求回调。旧 URL 返回 404 时重新取档案。自定义图片只用于展示；聊天请求无需携带图片或重复传入名字。

## 聊天协议

`GET /api/sessions` 的 `supported_client_capabilities` 声明 `assistant_profile_v1`、`prompt_bundle_v1`。发起聊天时在已有 `client_capabilities` 数组中加入 `assistant_profile_v1`，SSE 增加：

```json
{"type":"assistant_profile","profile":{"id":"default","name":"叶芃","revision":0,"avatar":{"kind":"logo","url":"/assets/brand/new-logo-original.png"}}}
```

终态 `done.assistant` 返回本轮固定身份快照；非流式聊天响应也包含 `assistant`。中途更名后当前回复仍使用开始时身份，下一轮使用新身份。建议将快照随该条助手消息保存；旧历史没有快照时保留缺失状态，当前全局档案用于展示，不回填推测的历史作者名。头像 URL 是当前资产引用，不是永久历史资源。

所有事件按请求与会话隔离。正文、卡片、步骤与记忆继续遵循现有协议；资料事件不会启动新请求。沿用 `interaction_timing_v1` 的真实阶段提示及卡片到达即展示，取消后丢弃迟到回调。

档案与提示词清单 API 为本机同源接口。远程聊天使用默认身份。本机用户可分别编辑名字、头像和 `personality.md`；人格接口及聊天元数据见 [人格编辑交接](personality-frontend-handoff.md)。`GET /api/assistant/prompt-manifest` 供开发诊断，返回静态资源版本和哈希。

## 前端完成条件

- 默认叶芃和 Logo、跨聊天更名、选择预览取消头像、分别保存、恢复默认均可操作。
- 保存失败保留草稿；重复点击、版本冲突、超时、坏图、旧头像响应得到明确处理。
- 进行中更名保持本轮身份，历史内容与来源不被改写。
- 记忆默认关闭，草稿经确认才入库；关闭或删除后的过期回执不重新显示。
- 真机检查字号、44dp 触控、安全区、照片选择器、加载反馈与取消；按现有设计边界记录验收。

后端回归覆盖接口、并发隔离、提示词组装及 Android 资源 staging。真实模型的语气、澄清次数和工具选择需记录供应商、模型、参数及 prompt manifest 后另行评估。

## 身份接口初次交付验证记录（人格编辑前）

- 档案、提示词、身份运行时及聊天 API：29 项测试通过；精简 Android 后端导入与提示词读取测试通过。
- `:app:stageBackendPython --offline` 成功，14 份提示词静态资源包含在 staging 中。
- 离线回归运行 92 套：89 套完整通过，2 套跳过真实 12306 联调，1 套旧前端检查将 `/api/memory/v2` 误匹配为 `/api/me`。修正为账户路由边界匹配后，该套独立复跑通过。合计 90 套完整通过、2 套含跳过。
- 本次验证不包含真实模型效果评测及客户端新增界面的设备验收。
