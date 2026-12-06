# 名称专用接口与 personality.md 前端交接

日期：2026-12-06。本次后端将提示词资源改为 Markdown，并提供应用内查看、编辑和恢复 `personality.md` 的接口。前端负责实现编辑器、预览和交互验收；接口、生命周期及状态处理按本文接入。

## 产品行为

默认人格原文见 [personality.md](../backend/app/prompts/personality.md)，完整提示词规则见 [组织说明](prompt-organization.md)。三款实际生成头像及提示词见 [头像资源说明](avatar-presets-generation.md)。

本次验证：94 套离线回归中 92 套完整通过，2 套跳过真实 12306 联调，0 失败；Android 后端和 Web 资源 staging 成功，15 份提示词资源及 3 张预设 PNG 均已包含。三张头像通过应用静态资源路由读取均返回 200 和实际 PNG。前端新增编辑器及头像选择界面需按下文完成设备验收。

助手资料包含三个独立编辑项：**名字、头像、personality.md**。默认名字由后端档案设为“叶芃”，默认头像使用新 Logo。名称通过专用接口设置；每轮开始时后端读取已保存名称，生成确定的身份上下文。默认人格文本使用通用称谓，不包含让模型选择名字、判断是否改名或自行设置身份的流程。

`personality.md` 是用户可编辑的 Markdown 文档，用于调整语气、回应长度、交流习惯、关注点和轻松程度。编辑器可以展示“你希望助手怎样与你交流”的简短说明，直接呈现当前全文。保存后供本机所有聊天在下一轮使用；这项设置独立于跨对话记忆开关。发起模型请求时，生效人格文本会作为请求上下文交给当前模型提供商。

名字的唯一设置来源是名称接口。人格文本中的改名要求不会修改档案；界面名称和回执名称始终取档案快照。工具权限、写入确认和事实验证由后端固定规则及程序校验控制。编辑人格可以改变表达偏好，运行能力仍以实际工具和接口为准。

## 接口总览

所有请求使用当前应用后端地址，以 `/api` 为前缀。接口仅允许本机 loopback 与同源调用，JSON 请求使用 `Content-Type: application/json`。

| 操作 | 方法与路径 | 修订域 |
|---|---|---|
| 读取名字、头像 | `GET /api/assistant` | 档案 revision |
| 设置名字 | `PATCH /api/assistant/name` | 档案 revision |
| 读取预设头像 | `GET /api/assistant/avatar/presets` | 只读目录 |
| 保存预设头像 | `PUT /api/assistant/avatar/preset` | 档案 revision |
| 上传头像 | `PUT /api/assistant/avatar` | 档案 revision |
| 恢复默认头像 | `DELETE /api/assistant/avatar` | 档案 revision |
| 恢复默认名字和头像 | `POST /api/assistant/reset` | 档案 revision |
| 读取人格全文 | `GET /api/assistant/personality` | 人格 revision |
| 保存人格全文 | `PUT /api/assistant/personality` | 人格 revision |
| 恢复默认人格 | `POST /api/assistant/personality/reset` | 人格 revision |

名称修改统一调用 `PATCH /api/assistant/name`。旧的 `PATCH /api/assistant` 已移除，前端应直接更新调用路径。头像接口详细限制见 [助手档案 API](assistant-profile-api.md)。

### 名称接口

先读取档案，取得当前 `revision`。示例请求：

```http
PATCH /api/assistant/name
Content-Type: application/json

{"name":"小芃","expected_revision":0,"confirmed":true}
```

成功返回完整档案：

```json
{
  "id": "default",
  "name": "小芃",
  "revision": 1,
  "avatar": {
    "kind": "logo",
    "url": "/assets/brand/new-logo-original.png"
  }
}
```

名称为 1 至 32 个字符，首尾空白会去除，控制字符、双向格式字符、换行和无效代理字符会被拒绝。前端显示名称时使用纯文本。名称与头像共享档案 revision，保存任一项后都要更新完整档案及头像 URL。

### 预设头像与上传

`GET /api/assistant/avatar/presets` 返回 `{presets:[{id,label,url}]}`。当前预设 ID 为 `rail-fox`、`rail-robot`、`mountain-bird`，资源地址为 `/assets/avatars/<id>.png`。前端使用服务端 label 和 URL 渲染候选图；默认 Logo 通过独立恢复头像操作选择。

选择流程为“浏览候选 → 点击预览 → 确认保存”，确认时调用：

```http
PUT /api/assistant/avatar/preset
Content-Type: application/json

{"preset_id":"rail-fox","expected_revision":1,"confirmed":true}
```

成功返回完整档案，其中头像为：

```json
{"kind":"preset","id":"rail-fox","url":"/assets/avatars/rail-fox.png"}
```

客户端按 `avatar.kind` 分别显示 `logo`、`preset`、`custom`；三种来源都以服务端完整档案回执更新生效状态。用户上传继续使用 `PUT /api/assistant/avatar`，内容为严格 Base64、MIME、expected_revision 和 confirmed；支持 PNG/JPEG/WebP，最多 2 MiB、400 万像素。预设和自定义图片均先预览再保存，取消保持原生效头像；失败保留可重试的预览状态。

预设选择、上传、恢复 Logo、更名共用档案 revision。预设图是打包静态资源，上传头像使用带 revision 的读取 URL。前端丢弃旧版本头像回调。后端 schema 2 自动迁移已有 schema 1 的档案，客户端按响应字段处理。

### 人格文档

`GET /api/assistant/personality` 返回以下字段：

| 字段 | 类型 | 含义 |
|---|---|---|
| `filename` | string | 固定为 `personality.md`，作为编辑器文件标题 |
| `content` | string | 当前完整 Markdown 原文 |
| `revision` | integer | 当前人格修订号，初始为 0 |
| `is_default` | boolean | 当前使用内置默认人格 |
| `sha256` | string | 当前内容的 SHA-256，64 位十六进制 |
| `max_bytes` | integer | 16384，服务端允许的最大 UTF-8 字节数 |

读取响应使用 `Cache-Control: no-store`。文档初次读取直接返回打包的默认内容，编辑器不自行拼接默认提示词。`filename` 是固定逻辑名，API 不接受文件路径。

保存提交完整内容：

```http
PUT /api/assistant/personality
Content-Type: application/json

{
  "content": "# 交流方式\n\n温和、直接，先回答我最关心的问题。\n\n## 篇幅\n\n简单问题简短回答，复杂问题讲清依据。\n",
  "expected_revision": 0,
  "confirmed": true
}
```

成功响应与 GET 同形，包含规范化后的完整内容、新 revision 和新哈希。界面以返回内容更新基线和编辑框，显示“已保存，下次回复生效”。

约束：内容须为非空 Markdown 文本，最大 16384 UTF-8 字节；拒绝 NUL、无效代理字符及除换行、制表等允许空白外的控制字符。后端规范化换行后保存。前端按 UTF-8 字节数检查大小，尤其注意中文与 emoji；服务器校验为最终依据。Markdown 标题、列表和普通段落均可使用。

`confirmed` 必须为 JSON 布尔 `true`，`expected_revision` 为非负整数；额外字段会被拒绝。用户点击“保存”即是此次明确提交操作，可按既有编辑器交互处理，不必在正常保存后再重复弹确认框。

### 恢复默认人格

```http
POST /api/assistant/personality/reset
Content-Type: application/json

{"expected_revision":3,"confirmed":true}
```

恢复操作也增加人格 revision，成功返回默认全文及 `is_default=true`。交互为“点击恢复默认 → 显示恢复说明并确认 → 提交 → 显示响应中的默认内容”。说明应明确本次会替换人格文本；编辑框内有草稿时同时说明草稿将被替换。取消确认继续保留草稿。

恢复人格与恢复名字/头像是不同操作。`POST /api/assistant/reset` 处理名字和头像；`POST /api/assistant/personality/reset` 处理人格。界面按钮分别命名，避免一个“恢复全部”按钮发出多个未经区分的写入。

## 编辑器与状态模型

推荐在现有设置页的“助手资料”中设置名字、头像和“personality.md”入口。人格页显示文件标题、可编辑原文，以及“编辑 / 预览”切换、“保存”、“恢复默认”。所有触控入口至少 44dp，沿用现有字体、颜色、系统安全区和返回行为。

编辑状态至少保存：`baselineContent`、`draftContent`、`revision`、`isDefault`、`sha256`、`loading`、`saving`、`error`。只在 GET 或成功写入返回后改变生效基线；输入操作仅更新草稿。切换预览或键盘收起应保留草稿、光标与滚动位置。

打开页面并行读取档案和人格；两份请求各自管理成功与失败。首次读取未完成时编辑器显示加载，保存暂不可用。读取失败提供重试；已有内容时保留已加载内容和未保存草稿。进入人格编辑不发模型请求，不生成标题或自动改写原文。

编辑器使用原始 Markdown 文本；预览使用现有 Markdown 组件并采用纯显示规则：原生/网页脚本和原始 HTML不执行，图片等远程资源不因预览自动抓取，链接由用户主动打开。预览内容与草稿一致；保存提交原文而非渲染后的 HTML。

保存期间防重复提交。成功后显示服务端返回的内容和版本；失败保留草稿。离开未保存页面时按现有导航风格提供“继续编辑 / 放弃更改”，让用户决定草稿去留。退出页面或切换账号/后端连接时废弃旧回调，避免迟到响应覆盖另一份文档。

### 两类 revision

档案 revision 供名字和头像共同使用，人格 revision 单独维护。即使两个数值恰好相同，也属于不同对象。保存人格不会更新名字头像的 revision；更名也不更新人格 revision。前端宜将两份状态对象分开存放，禁止用通用 `currentRevision` 混用。

人格原文是应用持久化设置，服务端已负责保存。前端可以保留编辑草稿以应对页面重建，但恢复草稿后仍须读取当前服务端 revision；避免把缓存内容当作最新生效版本。设置页不把人格内容混入个人记忆导入、聊天附件或头像上传。

## 错误、冲突与超时

| 状态 | 含义 | 前端动作 |
|---|---|---|
| 200 | 读取或写入成功 | 以完整返回值更新对应状态 |
| 403 | 非本机或非同源调用 | 提示在本机应用中操作，保留草稿 |
| 409 | expected_revision 已过期 | 保留草稿，重新 GET 后展示变化供用户核对 |
| 422 | 内容、长度、名称、确认、版本或字段无效 | 在对应输入区域显示说明并保留草稿 |
| 网络错误/超时 | 未取得可靠回执 | 保留草稿，先读取当前状态判断是否已保存 |

409 处理：保留用户草稿与原基线，读取最新文档，展示“人格已在别处更新”。用户可选择载入最新内容，或检查差异后使用最新 revision 再提交自己的草稿。禁止拿到新 revision 后自动重试覆盖。

保存或恢复超时后，先 GET 当前状态：若返回内容和本次期望一致，可据读取结果更新；若不同，展示当前生效内容供用户核对。客户端不要假定失败就一定未写入，也不要重复发送旧 revision 的恢复请求。

## 聊天接入与生效时机

`GET /api/sessions` 的 `supported_client_capabilities` 增加 `assistant_personality_v1`。客户端在聊天请求的 `client_capabilities` 中声明该值后，SSE 提供本轮人格元数据：

```json
{
  "type": "assistant_personality",
  "personality": {
    "revision": 2,
    "sha256": "此处为服务端返回的64位SHA256值",
    "is_default": false
  }
}
```

该示例中的哈希为说明占位；实际值直接保存服务端返回值。终态 `done.personality` 同样包含 `revision/sha256/is_default`，非流式响应也返回人格元数据。聊天回执不包含人格全文，全文只从编辑接口读取。

每轮回复开始时，后端读取一次名字快照和人格快照。用户在生成期间保存更改，当前轮继续使用开始时的快照，下次请求生效。身份事件仍采用 `{type:"assistant_profile",profile:...}` 和终态 `done.assistant`。名字、头像、人格元数据按各自字段处理。

推荐将 `assistant` 与 `personality` 元数据附在该条助手消息上，以便回看或问题排查。旧历史缺少字段时保留缺失，渲染使用既有回退方式；不把最新人格版本补写成旧回复生成时的版本。保存人格后更新设置页，不重启正在生成的回复，也不重写历史正文。

SSE 事件沿用请求/会话隔离与终态收敛。取消、重试和页面切换后丢弃旧回调。远程聊天使用默认名字与默认人格；本机自定义人格只供符合本机访问边界的请求读取。

## 实现定位与衔接

| 位置 | 用途 |
|---|---|
| `backend/app/api/assistant_profile.py` | 名称专用接口、档案和头像接口 |
| `backend/app/assistant_profile/` | 默认名、档案存储及本轮身份快照 |
| `backend/app/api/assistant_personality.py` | 人格读取、保存、恢复默认 |
| `backend/app/assistant_personality/` | 文档校验、独立 revision、持久化与本轮快照 |
| `backend/app/prompts/personality.md` | 默认可编辑人格模板 |
| `backend/app/prompts/main/*.md` | 固定职责、事实及工具规则 |
| `backend/app/agent_v2/prompt.py` | 确定身份、人格与上下文组装 |
| `backend/app/api/chat.py`、`backend/app/agent_v2/runtime.py` | 聊天能力协商和事件回执 |

提示词清单 `GET /api/assistant/prompt-manifest` 记录打包静态资源；用户自定义人格由其独立 revision 和 sha256 标识，两者分别用于调试。人格保存不是静态包修改，正常保存成功后下一轮直接生效。

相关交接：[助手档案 API](assistant-profile-api.md)、[叶芃整体交互](yepeng-interaction-design.md)、[记忆 v2](v2-memory-api.md)、[提示词组织](prompt-organization.md)。

## 前端验收清单

- 初次打开可查看默认 Markdown 全文；名字默认为叶芃，头像使用新 Logo。
- 预设头像的浏览、预览、取消、保存与上传互换可操作；恢复头像回到新 Logo，档案冲突处理正确。
- 更名只调用 `/assistant/name`；人格中写入其他称呼不会修改档案显示名。
- 名字、头像、人格分别保存并使用各自修订域；跨聊天和应用重启后能重新读取生效值。
- 编辑、预览、取消、页面重建和未保存离开保留或丢弃草稿的行为明确。
- Markdown 中文、emoji、代码块、换行和接近 16 KiB 的文本可正确计数与往返；超限和空白内容就地反馈。
- 预览不执行 HTML/脚本，不自动请求远程图片；显示文本和保存原文一致。
- 保存失败、版本冲突、结果未知、恢复默认取消、恢复默认成功均有可验证状态。
- 生成期间改名或改人格后，本轮快照保持；下一轮采用新值，历史消息元数据不回填。
- 记忆关闭时仍可编辑人格；人格保存不会自动开启记忆。
- 实机验证 44dp 触控、文本可读、键盘、系统安全区、长文滚动、加载与取消；记录视觉和操作验收结果。
