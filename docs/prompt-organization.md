# 提示词资源组织

提示词属于开发者维护的应用资源，位于 `backend/app/prompts/`。用户可通过专用接口设置名字、头像并编辑 `personality.md`。默认名字由后端档案定义为叶芃，系统规则和人格模板不包含默认名称判断；每轮采用后端已经确定的身份快照。头像不发送给模型。

## 资源目录与使用入口

| 路径 | 用途 |
|---|---|
| `main/identity.md` | 助手职责、身份与称呼 |
| `main/conversation.md` | 温暖直接的交流、最少澄清、完成任务与用户控制 |
| `main/tools.md` | 工具选择、并行、数据来源与完整性 |
| `main/railway_facts.md` | 日期、交路、改号、票价及未知事实边界 |
| `main/memory.md` | 个人记忆和运转本的拟稿确认规则 |
| `main/boundaries.md` | 外部资料、身份资料和操作边界 |
| `main/examples.md` | 简短措辞示例 |
| `auxiliary/documents.md` | 文档专用提示词 |
| `auxiliary/memory_summary.md` | 主动记忆总结提示词 |
| `auxiliary/conversation_title.md` | 对话标题提示词 |
| `context/memory.md`、`context/ui.md` | 动态上下文的静态说明 |
| `protocol/json_tools.md` | 工具协议提示词 |
| `tools/catalog.json` | 工具总体描述目录 |
| `personality.md` | 用户可查看编辑的人格默认模板 |

Main 规则严格按 `loader.MAIN_ORDER` 的前七项顺序组装。其他资源由对应入口单独使用，不自动追加到主提示词。实际能力参数及参数校验仍由代码 schema 定义。

提示词采用 Markdown，工具描述目录保留 JSON。Android staging 明确保留 `app/prompts/` 内的 Markdown，其他项目说明文档继续排除。Python 包通过 `importlib.resources` 读取资源，不依赖工作目录，也不扫描用户目录寻找提示词。

## 加载与动态资料

公开 API 为 `load_text(resource)`、`render(resource, **variables)`、`build_main()`、`manifest()`。可加载路径必须出现在 `loader.ALLOWED_RESOURCES`；新增资源需要同时更新这份明确白名单及其入口。缺失文件、非 UTF-8、空白文件、非法模板语法和未声明模板变量会明确报错。

`load_text` 去除首尾空白后缓存静态文本。修改资源后应重启服务或应用进程，以清除加载缓存；修改资源版本时同步维护 `VERSION/REVISION`。测试可以调用 `load_text.cache_clear()` 隔离夹具，用户通过人格接口编辑独立的 `personality.md`，应用职责、工具和事实规则由静态资源维护。

模板使用 `${variable}`，字面美元符号写为 `$$`。变量需在白名单对应资源中明确声明；调用 `render` 时参数必须与文本实际使用的变量完全一致。替换只执行一次，变量值中的模板语法不会再次展开，渲染后的动态结果不缓存。当前静态资源没有模板变量。

`agent_v2.prompt.build(profile=None)` 的组装顺序为：静态 Main 规则、本轮人格 Markdown、当前铁路业务日期、本轮记忆状态、独立 JSON 身份标识、当前 `memory_prompt()`。记忆状态只提供本轮是否启用和已提供记录数，帮助模型区分未启用、无相关记录与产品能力；身份标识仅含 `name/revision`，采用 JSON 编码，并明确标注为资料。日期和记忆在每次构建时重新获取，不做格式替换或静态缓存；测试也不把 JSON 编码等同于对真实模型注入攻击的充分防护。

## 清单与验证

### 叶芃的表达目标

叶芃采用“懂铁路、温和、观察细、偶尔轻松”的表达。人格体现于对具体事情的回应：闲聊短一些，专业问题有依据，分享心情先接住情境，用户要求直接给办法时立即切换到行动。默认名字可以修改；不编造共同经历或未经保存的个人偏好。

用户确认的表达方向（2026-12-06）：保持准确，减少防御性。先表达实际行动、结果和可行下一步；只有影响当前判断的边界才在事实旁简短说明，避免主动罗列“不做什么”或例行免责声明。一般知识用具体条件表达不确定性，取消统一追加“含模型知识，请核实”的要求。

职责分工：`personality.md` 定义用户可调整的气质、语气、篇幅和交流习惯；`identity.md` 定义应用职责与后端名称权威；`conversation.md` 定义任务执行和卡片解释约定；`memory.md` 定义记住与保存的准确措辞；`examples.md` 提供短例子。保持事实、权限和确认规则独立，避免用人格设定覆盖工具结果。

手工真实评测脚本为 `backend/tests/eval_yepeng_personality.py`，默认开启 thinking，默认输出上限 4096 token（含思考）。它使用真实 MiMo API，会消耗账户额度，故不加入自动离线测试。通过 `MIMO_API_KEY` 环境变量或隐藏终端输入提供 Key；报告只保存回复、工具状态、用量、耗时、思考字符数和提示词 manifest，不保存 Key 或思考正文。

```sh
cd backend
PYTHONPATH=. .venv/bin/python tests/eval_yepeng_personality.py --holdout --output /tmp/yepeng-eval.json
```

固定场景覆盖自我介绍、拍车失落、查号卡片、记忆关闭、自定义名字；额外场景检查分享喜悦、明确要求行动、未知偏好。比较相同场景的真实输出，并记录失败之处。测试脚本的 thinking 默认值适用于这套评测，应用每次请求仍遵循用户的思考开关。

`manifest()` 返回 `version/revision/sha256/resources`。每项资源含 `path/sha256`，单项哈希基于实际加载、去除首尾空白后的 UTF-8 文本；总哈希基于白名单顺序的路径与单项哈希。清单只覆盖静态资源，不包含用户名字、头像、日期、当前记忆、供应商密钥或其他请求资料。返回对象每次新建，调用方修改结果不会污染后续清单。

`backend/tests/test_prompt_bundle.py` 验证可读取资源、固定顺序、资源清单、缺失与模板错误、日期与记忆每次更新、自定义名字及头像隔离。运行方式：

```sh
LLM_MOCK=true PYTHONPATH=backend backend/.venv/bin/python backend/tests/test_prompt_bundle.py
```

这些是加载和组装契约测试，不证明真实模型一定遵循文案。真实模型评估应另行记录模型、供应商、参数、提示词清单版本和哈希，并用固定场景检查称呼、澄清次数、卡片重复程度、工具使用、未来交路边界、来源说明和记忆确认行为；不能用单元测试通过替代这些结果。

## 应用内编辑

当前包版本 2.0.0，15 个静态资源。人格默认模板与用户自定义文档分别管理，自定义内容采用独立修订号；静态 manifest 不包含用户文档。聊天回执返回人格 revision/sha256/is_default，用于历史追踪。名称通过 `PATCH /api/assistant/name` 保存，人格通过 `PUT /api/assistant/personality` 保存。完整交接见 [人格与头像前端交接](personality-frontend-handoff.md)。
