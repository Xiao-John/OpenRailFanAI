# 数据自动更新第一批实现

日期：2026-12-08。对应 [自动化研究方案](data-update-automation-research-20261208.md)。

## 已接通的运行链路

Main 后端启动后异步运行数据任务执行器，默认每天检查并应用 `gtfs,stations,rail_code`。调度不会等待下载完成后才开放首页；任务进度、下次检查时间和错误代码存于运行词典同目录的 `data_state.db`。已排队任务在下次后端启动后继续执行；关闭自动检查仍允许执行明确提交的任务。LM 不启动该服务。

数据集：

| 标识 | 来源 / 行为 |
|---|---|
| `gtfs` | GitHub GTFS Release → 校验下载 → 临时 SQLite → GTFS 事务导入 |
| `stations` | 12306 `station_name.js` → 记录数、字段与唯一性校验 → 本地 `station_lookup` → 重新加载站名与拼音索引 |
| `rail_code` | 现有 12306 官方车次公告适配器 → 当前批次快照校验与安装；相同 JS 哈希复用原内容版本 |
| `pack` | 独立 `data-*` Release → 完整快照校验 → 按各数据集版本合并；可手动提交或加入自动列表 |

配置见根目录 `.env.example`：

```dotenv
DATA_STATE_DB_PATH=
DATA_AUTO_UPDATE_ENABLED=true
DATA_AUTO_UPDATE_DATASETS=gtfs,stations,rail_code
DATA_UPDATE_INTERVAL_S=86400
```

间隔最小为 3,600 秒，默认 86,400 秒。`DATA_STATE_DB_PATH` 留空时为 `dict.db` 同目录的 `data_state.db`；相对路径按 `dict.db` 目录解析。词典路径沿用 `DICT_DB_PATH`。任务状态包含 `last_checked_at`、`last_success_at`、`next_check_at`、当前/可用版本与失败代码；时间以 Unix 秒表示。

## CLI 与接口

仓库根目录执行：

```bash
cd backend
PYTHONPATH=. .venv/bin/python -m app.data_sync status
PYTHONPATH=. .venv/bin/python -m app.data_sync check all
PYTHONPATH=. .venv/bin/python -m app.data_sync run gtfs
PYTHONPATH=. .venv/bin/python -m app.data_sync run pack
PYTHONPATH=. .venv/bin/python -m app.data_sync worker --once
```

`check` 获取元信息/源内容并校验，安装由 `run` 执行；两类任务分别去重。`check/run` 仅执行本次请求关联的任务；失败或等待重试时退出码为 1。`worker --once` 处理所有当前到期任务；常驻 `worker` 兼顾到期检查与恢复任务。外部 launchd/systemd 可定期运行 `worker --once`。

API：

- `GET /api/data/status`：本地版本、数据集更新状态、最近 100 条任务。
- `POST /api/data/jobs`：提交 `{"dataset":"gtfs","mode":"apply"}`，返回 202 与任务 ID；`mode` 可为 `check`。
- `GET /api/data/jobs/{id}`：任务阶段、结果、错误代码、重试时间。
- `GET /api/data/jobs/{id}/events`：SSE 进度；断开后可重新连接。

旧 `/api/updates/dictionary/apply`、`/apply/stream` 和 `/pack/apply` 在实际 App 生命周期中委托持久任务执行器，保留旧响应结构与显式版本检查。客户端取消观察不会删除持久任务；使用任务 ID 查看最终结果或重试状态。直接挂载旧 router 的测试/兼容宿主仍可使用原直接执行路径。

## 一致性与恢复

- 更新状态独立存储；任务使用短事务领取 60 秒租约，每 10 秒续期。多个后端 worker / CLI 共用任务库时只执行一个任务。安装提交前再次检查所有权，失去租约时事务回滚。
- 下载完成后存为任务私有资产，重启时重新验证长度和 SHA-256 后复用；解析中断时重建临时库。半个下载文件重新下载。
- 公共数据库事务内写安装收据；若数据已提交而状态库尚未写成功，重启后根据收据完成任务，不重复联网安装。
- 网络错误、限流和忙状态采用随机抖动指数退避，最多自动尝试 8 次；GitHub `Retry-After` 和限流恢复时间可延长等待。格式/校验失败终止本任务；调度器下次到期检查可创建新任务。
- 整库安装已改为数据集合并，避免替换文件后旧连接指向旧数据库，并保留 WAL。GTFS、轨网、EMU、机位、站名各自比较版本。OSM 站序不会覆盖本地社区站序；站档案按来源所有权更新，同名的本地回填优先保留。旧 EMU 记录可通过已有 `raw_json.source` 识别。
- 包内词典合并已补轨网、EMU、站档案、OSM 站序和独立结构化机位版本。iOS 启动改为传入包内词典路径，让公共后端按版本合并。
- 保存最近两份 SQLite backup。安装提交后更新 generation，查询缓存按 generation 隔离；轨网文件签名包含 WAL。
- 完成和终止的任务资产会清理；重试任务保留已验证资产；任务历史保留最近 100 条完成记录与全部活动任务。

## 构建与发布

构建命令：

```bash
cd backend
PYTHONPATH=. .venv/bin/python -m app.updates.packaging \
  data/dict.db ../dist/data/data-20261208-1 data-20261208-1
```

从 SQLite backup 得到一致性快照，给快照写数据包版本，产出 `dict.db.gz`、`dict.db.gz.sha256` 和 `manifest.json`。manifest 记录各数据集版本元数据、行数及逻辑表哈希。运行库中的版本不会因打包而改变；本地安装收据与来源所有权记录不进入公共包。

`scripts/release/publish_data_pack.sh` 使用该构建器，资产置于 `dist/data/<tag>/`，同名目录/Release 拒绝覆盖，发布描述使用当次计数。执行发布脚本会创建 GitHub Release；本批实现验证了本地构建与安装。

## 验证记录

- 新增 `test_data_sync.py` 的 26 项测试，核心更新相关测试合计 62 项通过。覆盖 WAL 旧读连接、新旧数据集混合、随包完整导入、本地回填、来源归属、坏轨网回滚、过期租约提交回滚、跨连接领取、检查/安装隔离、下载复用、收据恢复、取消、限流退避和 SSE 重连。
- 真实本地快照完成打包与临时安装往返：压缩包 12,058,403 字节；安装得到 5,386 个 GTFS 站、71,845 个轨网节点、5,227 条线路站序、4,686 组动车组、9,529 个站档案及 978 个结构化机位。
- 真实 12306 检查和临时副本安装成功：站名 3,423 条；当前批次新旧车次成功安装。GitHub GTFS 检查遇到限流后持久记录 `retry_wait/rate_limited`。
- 最后一次全量离线检查：97 套件中 89 完整通过、2 含跳过、6 失败。失败涉及并行修改中的记忆/提示词、配置项，以及已在干净基线复现的发布、前端密钥存储和车次快照计数问题。四个 `DATA_*` 配置已补齐，后续配置失败项为并行新增的 `SESSION_STATE_PATH`。定向复测结果、基线对照见 [验证记录](verification/data-update-implementation-20261208.json)。

## 后续批次

当前自动调度在后端进程运行期间执行，进程关闭期间依靠下次启动恢复。Android WorkManager、iOS BGTaskScheduler、首次安装云端资产引导、集中 OSM/EMU 源更新、机位模型增量任务、来源分发策略 manifest 和查询结果持久缓存属于后续批次。

新旧车次在线适配器仍使用现有 `2026-11-25` 批次语义，后续调图需先增加新批次生效日期解析。发布 manifest 当前作为可检查产物，客户端沿用 GitHub 资产 SHA-256 和数据库校验；manifest 强制验证、独立数据包下载、字节级断点续传与跨请求 generation 快照仍需继续实现。
