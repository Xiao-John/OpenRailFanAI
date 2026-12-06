# 助手档案本地 API

助手默认名字为「叶芃」，默认形象使用现有品牌 logo。名字和头像是展示档案，由用户明确修改。图片仅作为本机展示资产保存和读取，不上传模型，不参与提示词，也不解释其中的指令。改名及恢复默认只修改助手档案。

SQLite 文件由 `Settings.assistant_profile_path` 指定，默认在词典数据库同目录的 `assistant_profile.db`。数据库 schema 为 2，单例保存名字、修订号、头像二进制、MIME 和预设头像 ID；旧 schema 1 由后端自动迁移。默认读取可直接返回默认值，不创建文件。`default_profile()` 每次生成独立默认快照，不读取本机自定义配置，供无权访问个人档案的请求使用。

## 档案快照

```json
{
  "id": "default",
  "name": "叶芃",
  "revision": 0,
  "avatar": {
    "kind": "logo",
    "url": "/assets/brand/new-logo-original.png"
  }
}
```

Android 在 `avatar.kind=logo` 时使用既有 `brand_logo` 资源。自定义头像返回 `avatar={kind:"custom",url:"/api/assistant/avatar?revision=N",mime:"image/png"}`。预设头像返回 `avatar={kind:"preset",id:"rail-fox",url:"/assets/avatars/rail-fox.png"}`。所有成功修改返回完整新快照，并将 revision 增加 1。

## 接口

全部接口要求本机 loopback 调用，并拒绝跨源 Origin 或 `Sec-Fetch-Site: cross-site`。这些是本地应用接口。

| 方法与路径 | 请求 | 返回 |
|---|---|---|
| `GET /api/assistant` | 无 | 当前档案，`Cache-Control: no-store` |
| `PATCH /api/assistant/name` | `{name,expected_revision,confirmed:true}` | 改名后的完整档案 |
| `GET /api/assistant/avatar/presets` | 无 | `{presets:[{id,label,url}]}` |
| `PUT /api/assistant/avatar/preset` | `{preset_id,expected_revision,confirmed:true}` | 选择预设后的完整档案 |
| `PUT /api/assistant/avatar` | `{image_base64,mime,expected_revision,confirmed:true}` | 自定义头像后的完整档案 |
| `GET /api/assistant/avatar?revision=N` | 当前档案修订号 | 原始图片 bytes，指定 MIME、ETag、no-store、nosniff |
| `DELETE /api/assistant/avatar` | `{expected_revision,confirmed:true}` | 恢复 logo 后的档案，保留当前名字 |
| `POST /api/assistant/reset` | `{expected_revision,confirmed:true}` | 恢复「叶芃」及 logo 后的档案 |

`confirmed` 必须是 JSON 布尔 true，`expected_revision` 必须是非负整数。变更以 SQLite 事务执行，版本不符返回 409。前端重新读取当前快照，让用户核对后再提交。名称和头像分别保存；两个修改请求之间使用前一个成功响应的新 revision。

名字为 1 至 32 个字符，首尾空格会去除，拒绝空白名字、控制字符、双向格式控制、换行和无效代理字符。请求额外字段被拒绝。

头像仅支持 PNG、JPEG、WebP；最大 **2 MiB**，最大 **4,000,000 像素**。Base64 必须严格合法，声明 MIME 必须与图片签名匹配。使用已有图片头部检查，并补充 PNG 块 CRC、压缩数据长度和滤波边界、JPEG 段及结束标记、WebP 容器块边界检查，拒绝明显损坏或截断文件。验证不转码，不依赖额外图片库；不将编码边界验证描述为完整图片解码。SVG 和 GIF 不支持。

旧 revision 的自定义头像请求返回 404；头像删除或恢复默认后同样返回 404，不返回旧图片。所有图片响应 `no-store`，ETag 与 revision 绑定。前端仍需丢弃早于当前档案 revision 的异步头像响应，避免加载过程中切换档案时旧响应覆盖新形象。名称修改也会增加 revision，继续使用返回快照中的新头像 URL。

错误状态：403 本机/同源约束不满足；404 自定义头像不存在或版本已过期；409 档案修订号冲突；422 确认、名字、图片、版本或字段无效。失败请求不会覆盖既有头像或名字。

名称使用专用 `/api/assistant/name` 接口，旧的 `PATCH /api/assistant` 已移除。名称由档案确定，模型不参与名称设置；人格编辑采用独立修订域，详见 [personality.md 前端交接](personality-frontend-handoff.md)。

预设头像提供 `rail-fox`、`rail-robot`、`mountain-bird`，资源 URL 为 `/assets/avatars/<id>.png`。前端读取服务端 label 并显示图片；选择后先预览，用户确认保存时调用 `/avatar/preset`。预设选择、上传与恢复默认共用档案 revision。默认 Logo 单独通过恢复头像操作选择。用户上传新图后替换预设，选择预设后替换自定义图；成功响应为最终生效状态。
