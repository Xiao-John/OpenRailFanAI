# 助手预设头像资源

生成日期：2026-12-06。使用内置图像生成工具，各头像单独生成。资源作为可选助手形象，默认形象继续由助手档案中的默认 Logo 定义。

| ID | 显示建议 | 项目文件 | 尺寸 |
|---|---|---|---|
| `rail-fox` | 列车小狐 | `frontend/assets/avatars/rail-fox.png` | 1254 × 1254 PNG |
| `rail-robot` | 铁道机器人 | `frontend/assets/avatars/rail-robot.png` | 1254 × 1254 PNG |
| `mountain-bird` | 山间小鸟 | `frontend/assets/avatars/mountain-bird.png` | 1254 × 1254 PNG |

三个文件均保留生成原始像素，背景为不透明色。已目视检查主体、表情及无文字要求；面部位于中心，可作为方形或圆形头像展示。前端应使选择预览与最终裁切一致，检查狐狸耳尖等外缘细节，避免选择后呈现不同构图。

静态预设通过 catalog ID 选择。文件为约 1.7–2.3 MiB 的原始资源；预设选择无需将图片再转为 Base64 上传，自定义上传的大小限制单独遵守。

## 生成提示词

### rail-fox

```text
Use case: stylized-concept. Asset type: square app assistant avatar, friendly railway enthusiast companion. A small warm orange fox bust wearing a neat navy conductor cap with a tiny abstract silver rail emblem, alert kind eyes, subtly smiling, modern soft painted illustration, clean navy and muted warm cream palette, simple pale cream background. Center entire head and ears in inner 70% safe circle for round avatar cropping. Rich polished illustration but simple readable shapes at 48 pixels. No text, letters, watermark, border, UI or photorealistic humans.
```

### rail-robot

```text
Use case: stylized-concept. Asset type: square app assistant avatar, friendly railway enthusiast companion. A compact silver and pale blue robot whose rounded head subtly resembles the nose of a high-speed train, two warm amber eye lights, friendly attentive expression, shoulders visible, polished soft 3D illustrated style with restrained details. Deep navy background, gentle blue rim light. Center whole face in inner 70% safe circle for circular avatar cropping. Readable silhouette at 48 pixels. No text, letters, watermark, border or UI.
```

### mountain-bird

```text
Use case: illustration-story. Asset type: square app assistant avatar, friendly railway enthusiast companion. A charming small teal mountain bird, three-quarter bust, warm cream face, tiny russet scarf, curious gentle eyes, with very simplified blue mountain silhouettes in soft pale sky behind it. Elegant textured editorial illustration with clean bold shapes, calm nature and travel mood. Bird centered completely in inner 70% safe circle for round avatar cropping. Readable at 48 pixels. No text, letters, watermark, border or UI.
```

生成原件位于 `/Users/xylo/.codex/generated_images/01a24aaf-2f6e-7a01-a2cc-ad46fe189a2c/`，应用引用使用项目内文件。资源预览与可用性检查不替代最终客户端的圆形裁切、小尺寸显示及设备验收。
