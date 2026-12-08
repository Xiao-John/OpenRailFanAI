# 数据获取、持久化与自动更新研究

研究日期：2026-12-08（Asia/Tokyo）。代码基线：`45f636522e75f1b7aca0368b9ce59f70700bac09`。

建议采用“集中构建公共数据快照 → 按数据集发布版本 → 客户端自动检查和事务导入 → 实时查询按需缓存”的流程。现有代码已具备主要数据读取、SQLite 导入与校验下载能力，下一步应补齐按数据集的版本管理、安装一致性和持久任务状态，再接入定时触发。

本报告记录现状、复现实验及候选实现契约。报告中的新表、新接口、频率和调度均为建议。实际证据摘要见 [本地核查记录](verification/data-update-audit-20261208.json)。

## 1. 当前数据获取与存储

| 数据 | 获取路径与实现 | 当前持久化方式 | 更新触发与缺口 |
|---|---|---|---|
| 12306 站名、电报码、拼音、城市 | `station.lookup` → `_rt12306.ensure_loaded()` → `mcp_12306` 的 `StationService.load_stations()` | 依赖包中的 `resources/station_name.js`，加载后缓存于内存 | 本地安装的依赖实现默认读包内文件；项目未提供独立的站名表下载更新。修改 `dict.db.station_profile` 不能自动更新此索引 |
| 车次身份、图定经停 | `search.12306.cn/search/v1/train/search` → `kyfw.12306.cn/otn/czxx/queryByTrainNo`；实现 `_rt12306.py`、`train_schedule.py` | 车次身份和经停各 3,600 秒进程内缓存；离线回退读 GTFS | 按需查询；重启后在线缓存消失 |
| 实时余票、执行票价 | 12306 leftTicket、票价查询；`ticket_query.py`、`ticket_price.py`、`ticket_snapshot.py` | 请求内原始售票记录共享；工具结果另有短期内存复用 | 按需查询；日期、区间、车次、查询配置影响缓存键 |
| 车站大屏 | POST `mobile.12306.cn/wxxcx/wechat/bigScreen/queryTrainByStation` | `_SCREEN_TTL_S=600`，内存缓存 | 按需查询；`docs/datasources.md` 的“60 秒”记录已落后于代码 |
| 当日及历史车组交路、车辆详情 | `api.rail.re/train/{code}`、`/emu/{number}`；12306 `getCarDetail` 补充；`emu_routing.py` | 交路查询直接调用工具；`getCarDetail` 内存缓存 3,600 秒 | 当前无统一交路持久缓存；历史记录时间与查询日期须分别保留 |
| GTFS 时刻、站点坐标、累计里程 | `wensimehrp/chinese-railway-gtfs` Release 的 `output_gtfs.zip` | `dict.db` 的 `g_stop/g_trip/g_stop_time`；`meta.gtfs_tag/gtfs_pulled_at` | `dictionary.py` 提供检查、临时库构建、事务合并；API 与 Android 入口手动触发。`mirror_dict.py --gtfs` 是另一条导入路径 |
| 线路汇总 | jprailfan `tools/stat/index.php?key7=所有线路输出到本页` | `line_master`、`lines_pulled_at` | `mirror_dict.py --lines`，30 天新鲜度判断，需运行脚本 |
| 线路逐站、车站档案 | jprailfan `linename` / `statinfo`；`app/data/dict.py` | `line_station/station_profile`，成功查询后回填；每项有 `fetched_at` | 已有记录默认一直复用；`force=True` 才重抓，缺少到期重验队列 |
| 最短径路、指定线路 | `rail_line.py` 优先使用本地轨网/站序；缺少结果时请求 jprailfan `dert/index.php` | 本地轨网在 `dict.db`；在线指定径路有 1 小时内存缓存 | 全国轨网已实现，旧 `v2-data-roadmap-report.md` 的“轨网待建设”描述已过时 |
| 全国轨网及 OSM 站序 | 手工提供 `.osm.pbf` → `scripts/build_osm_rail_graph.py`，结合 GTFS 与站档案对齐 | `rail_graph_node/rail_graph_edge`；`line_station.region='osm'`；构建时间和文件名写入 `meta` | 脚本从本地文件构建，尚无来源下载、PBF 哈希/时间、依赖版本跟踪和调度 |
| 动车组配属档案、全国站档案 | 手工提供 EMU-Archive 的 `prisma/data/emu.db` → `import_emu_archive.py` | `emu_archive/station_profile`，并回填轨网/站序的电报码 | 已有导入器；未记录上游 commit 与文件哈希。站档案使用 `INSERT OR IGNORE`，重跑不会更新已存在的同源档案 |
| 新旧车次对照 | 12306 `trainPrefix.html?tab=t2` → 动态发现 `trainPrefix.<hash>.js`，只解析 JSON；另有快照导入脚本 | 随代码 `aliases.json`；在线索引默认缓存 1 小时；`/api/rail-code/sync` 可写 `rail_code_snapshot` | 可在线同步，缺少持久定时任务；当前解析器生效日期固定为 `2026-11-25`，后续调图需建立独立批次语义 |
| 拍车机位原文与结构化结果 | 搜索建库、B 站文章抓取 → LLM 清理 → 交叉复核/标注 → 导入 | JSONL 中间产物；`photo_spot_seed/doc/clean`、`photo_annotation_doc/issue` | 多个脚本分别维护文件、批任务 ID 和复核日志，尚未统一按原文哈希增量更新及失效关联标注 |
| 公布参考票价 | `published_fares.py` 按车次、区间、有效期读取本地记录 | `published_fare`，含来源、有效期和抓取时间 | 当前本地实库没有此表；项目有读取与更新 schema，未发现完整采集管线 |
| 旧离线车次目录 | `train_db.py` 下载 `kyfw.../train_list.js` | 代码目录下 `.train_cache.json`，临时文件原子替换；默认 30 天 TTL | 原站内容停留在历史数据。重新下载只能刷新文件时间，不能证明目录内容更新；移动端需迁入可写数据目录 |
| 网页、知识搜索、外链 | `web.fetch/web.search`，Bing 中国与百度；cnrail 地图链接及受限货运工具 | 通用查询主要在请求中使用；明确建库时由机位脚本保存 | 应以明确数据集或 URL 内容变化为更新单位；搜索摘要时间不能当作事实生效时间 |

实时查询有多层缓存。`registry.py` 对 `ticket.query/train.schedule` 的 15/30 秒复用，与 `_rt12306.py` 的底层 TTL、`ticket_snapshot.py` 的请求内共享分别生效；`_RAW_ROWS_TTL_S=300` 也属于底层路径。实施持久化时应逐条核对实际调用链和原始采样时刻，避免重新包装结果后把旧采样时间重置。

## 2. 本地数据实测

当前 `backend/data/dict.db` 为 **35,131,392 字节（35.13 MB）**，SQLite `journal_mode=delete`。

| 数据集 | 当前数量 | 数据版本或本地导入时间 |
|---|---:|---|
| GTFS 车站 | 5,386 | `gtfs-20260913-040340` |
| GTFS 车次 | 14,674 | 同上，包含占位车次 |
| GTFS 经停 | 131,247 | 同上；抓取时间 `2026-09-15T10:22:19Z` |
| 线路汇总 | 758 | `2026-09-15T10:22:20Z` |
| 线路逐站 | 5,227 | 其中 OSM 5,193 条、其他来源 34 条 |
| 轨网节点 / 边 | 71,845 / 101,228 | 构建于 `2026-12-07T05:27:27Z` |
| 动车组档案 | 4,686 | 导入于 `2026-12-07T11:38:00Z` |
| 车站档案 | 9,529 | 存在 9 月与 12 月不同来源批次 |
| 机位种子 / 原文 / 清理结果 | 2,562 / 1,100 / 978 | 清理结果导入于 `2026-12-08T02:28:52Z` |
| 机位已标注 / 争议项 | 60 / 130 | 标注新鲜度需继续关联原文内容哈希 |
| 整库数据包 | — | `data-20261208` |

**数据包日期已经更新，GTFS 内容仍为 9 月版本。** 数据包发布日期、源内容版本、源内容时间、本地检查时间、本地安装时间应分别管理。12 月导入并不能证明上游每条档案也是 12 月修改。

本次公开 GitHub API 核查中，GTFS latest Release、`data-20261208` Release 和 EMU-Archive 数据文件 commit 查询均返回 HTTP 403，因此上游最新版本、当前 Release 资产和文件更新时间未获在线确认。上述数值来自本地实库。

## 3. 现有更新链路及需要先处理的问题

现有 GTFS 链路：检查 Release → 验证资产大小与 GitHub SHA-256 digest → 下载临时文件 → 导入临时 SQLite → 检查引用关系/非空/数据库完整性 → 事务更新 GTFS → 返回本地版本。`dictionary.merge()` 还提供更新前 SQLite backup，并按数据版本避免 GTFS 降级。

现有整库链路：检查前 50 条 App Releases 中的 `data-*` → 下载 `dict.db.gz` → 解压临时文件 → `quick_check` 与非空 `g_stop` 检查 → `os.replace` 替换数据库 → 清理部分缓存。发布脚本为 `scripts/release/publish_data_pack.sh`。

以下三项在临时目录、最小 SQLite fixture 中复现：

1. **整库更新后部分查询仍读旧库。** `app/data/dict.py` 保存全局只读连接 `_conn`；`install_pack()` 替换文件后只清轨网与车次对照索引，未重建该连接。实验中磁盘已是新站名，`dict._read()` 仍返回旧站名。
2. **整库更新可回退某个数据集并丢失本地回填。** 将包含旧 GTFS 的新 `data-*` 包安装到含较新 GTFS 的目标，安装成功、GTFS 发生回退、本地额外站档案消失；该安装路径未生成更新前 backup。当前下载校验解决文件一致性，数据集版本比较仍需补充。
3. **包内合并遗漏已实现的数据集。** `sync_bundled()` 的目标 schema 会创建轨网和动车组表，但 `merge(..., bundled=True)` 未复制轨网、EMU 档案、`photo_spot_clean`、站档案等新增数据。包含轨网/动车组记录的 fixture 首次合并后，目标这两类记录均为 0。Android 启动经过此路径；各端应分别验证首次安装与升级。

代码核查另有这些自动化障碍：

- `dictionary.LOCK` 为进程内 `threading.Lock`；按需回填、外部构建脚本及其他进程未统一经过该锁。整库替换后的 `-wal/-shm` 删除需要与全部连接/写入协调。当前实库为 DELETE journal，这项是并发和 WAL 场景的实现缺口。
- `dictionary.build_feed()` 的临时库校验比 `mirror_dict.fetch_gtfs()` 更完整，两条 GTFS 导入路径应统一。schema 在脚本与后端中也有重复定义。
- 包内 GTFS 合并与按需写入没有统一的数据 generation；仅凭 mtime/文件大小刷新索引不足以表达跨数据集依赖。
- `publish_data_pack.sh` 直接给运行库写版本，再对运行文件 `gzip`；已有同名 Release 时 `--clobber`。构建应从 SQLite backup 快照开始，修订使用新版本。脚本的发布描述还含固定覆盖率、固定城市数，应改为当次质量报告中的实测值。
- GitHub `releases?per_page=50` 不能保证长久发现最新数据包；需要分页，或维护独立的当前数据包 manifest。
- Android GTFS 更新由应用级协程和前台服务执行，部分状态写入 SharedPreferences，进程重建提示“上次中断”。整库卡片另走 Compose coroutine；两条路径应共用持久任务引擎。
- iOS 仅在本地库不存在时复制随包词典；当前手动触发的 iOS workflow 不会准备缺失的公共数据包。数据热更新需要跨端引导和状态接入。
- `station_profile` 混合 jprailfan 与 EMU-Archive 字段，OSM 来源借用 `region='osm'` 表示；需要明确来源归属后才能正确更新同源记录、处理删除与优先级。
- 站名库更新后，还要同步 `_ALL_STATIONS_CACHE`、`_STATION_NAME_SET`、拼音索引与依赖站名的匹配缓存。
- 新旧车次的后续公告须携带独立生效日期、终止日期与冲突判定；当前固定批次解析器需要先扩展。

## 4. 推荐持久化结构

继续使用 SQLite，按职责设置以下边界：

| 存储 | 内容 | 更新方式 |
|---|---|---|
| `dict.db` | 已安装的公共参考数据：GTFS、站名表、轨网、EMU、已发布机位等 | 按数据集比较版本，在一致性事务中合并 |
| `data_state.db`（新增） | `dataset_state`、`update_job`、`update_run`、本地来源覆盖记录、待刷新的线路/站档案键 | 普通 SQLite 事务；不纳入公共包 |
| `query_cache.db`（后续新增） | 有容量/TTL 的公开接口结构化快照 | 按需读写、到期清理；与个人会话独立 |
| `data/artifacts/<dataset>/<sha256>/`（新增） | 源文件、原始正文、下载完成的不可变资产、质量报告 | 内容哈希寻址，发布和恢复引用相同输入 |

建议先把更新状态从 `dict.db` 独立出来，再把现有按需回填的站档案/线路明细迁为本地覆盖层。公共表与本地覆盖层按来源和优先级合并，迁移完成前，导入事务需显式保留本地回填。

`dataset_state` 至少记录：

```text
dataset_id / source_id / source_url
installed_version / installed_sha256 / schema_version / installed_at
available_version / source_updated_at / effective_from / effective_until
last_checked_at / etag / last_modified
last_success_at / next_check_at / failure_count / last_error_code
dependency_versions / row_counts / quality_report_ref / generation
```

其中 `source_updated_at`、有效期允许为空；上游没提供时如实保留未知。相同内容重验成功只推进 `last_checked_at`，不重写源内容时间。日期、来源、坐标系、图定/实时语义随数据记录保留。

每个数据集适配器统一实现 `check → fetch → parse → validate → install`，CLI、客户端和服务端复用相同服务函数。新建 CLI 可约定为 `python -m app.data_sync check/run/status`；该入口尚待实现。

## 5. 持久任务与安装契约

任务状态建议为：

```text
queued → checking → downloading → validating → installing → succeeded
                      ↘ retry_wait                    ↘ failed
```

- `update_job` 保存唯一任务键 `(dataset_id, desired_version, variant)`、执行租约、尝试次数、下一次重试时间、已验证资产路径和校验结果。状态转换需持久提交。
- 用 `data_state.db` 的短事务获取单执行者租约并定期续约；所有公共库安装使用同一跨进程提交协调。网络下载和 OSM 构建放在租约管理的长任务中，避免长时间占用数据库写事务。
- 重启后检查过期租约与任务产物：完整且哈希正确的下载可继续校验/安装；损坏或不完整下载重新获取。HTTP Range 恢复要同时确认 ETag/长度与最终完整哈希。
- 对网络失败采用带随机抖动的指数退避，读取 `Retry-After`；格式错误等确定性失败终止本版重试，等待新版本或手动重试。
- `installing` 前先生成 SQLite backup，重新读取当前版本与依赖，执行非降级判断；关联表和版本元数据在同一事务内提交。
- 首选扩展 `dictionary.merge()` 进行事务内数据集合并，让已打开的查询连接读取后续提交。首次建库可从已验证完整快照初始化；确需文件替换时统一进入维护窗口，等待读写完成、处理 WAL、关闭旧连接、替换并发布新 generation。
- `data_state.db` 与 `dict.db` 分离后存在跨库完成窗口。公共库事务中写入安装收据（任务 ID、数据集版本、哈希、generation）；重启时依据收据补写任务成功状态，安装操作应幂等。
- 生成新的数据 generation 后，统一失效站名投影、拼音/实体索引、车次对照、轨网与依赖本地字典的工具缓存。在途查询固定 generation，后续查询再切换到新版。
- 保留最近两份成功的安装快照，并按磁盘预算清理下载与历史运行记录。失败时以安装收据和当前数据库完整性决定恢复动作。

## 6. 更新频率与执行位置

以下为起始策略，可根据变化率、失败率和用户使用情况调整。检查频率与实际重建频率分别控制。

| 数据集 | 建议检查频率 | 持久化与执行位置 |
|---|---|---|
| 12306 站名表 | 每日一次条件请求 | 集中抓取并验证，随公共数据包下发；客户端优先加载可写快照，失败回退包内资源 |
| GTFS | 每日查 Release，有新版本才下载 | 集中构建/客户端更新器复用同一导入器；保持 GTFS 独立版本 |
| 新旧车次对照 | 每日检查公告资源哈希，调图期可提高检查频率 | 相同哈希跳过；批次与生效日期单独入库 |
| EMU-Archive | 每日检查数据文件 commit/哈希 | 集中导入；更新同源旧记录，保留其他来源字段；记录删除或退役状态 |
| OSM 全国轨网 | 每周检查源快照，按变化与需求重建 | 集中构建，跟踪 PBF 哈希、快照时间、GTFS/站档案依赖及构建器版本 |
| 线路汇总 | 每 30 天 | 单次获取汇总，集中构建 |
| 线路逐站、站档案 | 按热度/过期时间低频分批重验 | 本地命中即返回；到期只入队一次；集中任务或单安装本地队列执行，个人站点请求间隔至少 2 秒 |
| 机位发现 | 每周有限额增量发现；热门/变更条目优先重验 | 持久保存 URL、原文哈希、模型版本、提示版本和抽取/复核状态 |
| 公布参考票价 | 按具备明确有效期的来源更新 | 来源、有效期和币种验证后入库；先补齐可用来源适配器 |
| 在线图定经停、车次身份、车辆详情 | 按需查询 | 可从现有 1 小时策略开始增加持久缓存；车次、运行日期、始发站日期等构成缓存键 |
| 余票、执行票价、大屏、当日交路 | 按需查询，复用现有各接口缓存窗口 | 保存原始采样时间与日期；陈旧快照只作为明确历史快照。历史交路不能自动提升为当日担当 |

机位管线的增量单位应从“是否存在 cv_id/URL”升级为 `(source_url, content_hash, extractor_revision, reviewer_revision)`。原文改变后使旧抽取和旧标注进入待重验状态，保持争议项的来源与处理历史。现有 `crawl_bilibili_articles.py`、`clean_spots_llm.py`、`mimo_batch_spots.py`、`qa_repair_spots_glm.py` 可以分别封装为任务步骤；模型任务保存 batch ID、费用预算和结果哈希，避免重启后重复提交付费请求。

## 7. 集中构建、发布与各端触发

集中构建建议使用独立的一次性 CLI 任务，由 CI 或常驻构建机调度。OSM 原始文件及模型建库成本集中承担；客户端消费已验证的参考数据。

每次构建从最近一次合格快照恢复到 staging，按依赖顺序更新：基础 schema → GTFS/站名与站档案 → EMU → 依赖发生变化的轨网 → 机位/票价等独立数据。源内容未变化的步骤跳过；质量验证完成后才生成发布产物。

发布使用新 `data-YYYYMMDD[-N]`，包含 `dict.db.gz`、`manifest.json`、哈希与质量报告。manifest 逐数据集列出来源、版本、schema、内容哈希、依赖版本、记录数和时间。使用 `sqlite3.Connection.backup()` 生成发布快照，再给快照打版本、压缩与计算哈希。`scripts/android/stage-dictionary.py` 已有 backup 与完整性检查，可提取为共享基础能力。

近期沿用全量包作为传输载体，安装时逐数据集合并；数据增长后按 manifest 下载单数据集包。相同资产版本保持内容不可变，新修订发布新 tag。校验沿用现有 GitHub digest 检查，并增加 manifest 与解包内容的一致性验证。

来源分发策略需要落入构建规则：当前 `docs/datasources.md` 与 `docs/run.md` 对第三方整表分发设有限制，同时已有整库公开发布脚本。manifest 为每个源声明允许的分发方式；公共包只收录符合该规则的数据，其他来源保留安装侧按需缓存。这一现有约束需要在自动发布前统一。

各端使用相同任务状态与更新服务：

- **Android**：WorkManager 的 unique work 定期唤醒元数据检查，结合网络/电量条件、首次运行与回前台补查；进程终止后的恢复交给持久任务状态。下载过程和现有前台服务整合。实际 Python 后端启动、端口探测、服务就绪及结束交接需要设备验证。
- **iOS**：启动/回前台按 `next_check_at` 补查；BGTaskScheduler 提供系统允许时的后台机会。系统后台执行时间不固定，以持久任务的恢复和下次前台补偿保证最终更新。
- **桌面/服务器**：单个外部 scheduler 定时运行同一 CLI（如 launchd/systemd timer）；FastAPI 多 worker 部署依靠任务租约去重。lifespan 用于恢复状态与连接资源管理，首次界面加载异步触发检查。
- **WebUI**：读取后端数据状态与任务进度，通过后端触发任务。SSE 断开后可依据任务 ID 继续观察。

建议统一状态接口为 `GET /api/data/status`、`POST /api/data/jobs`、`GET /api/data/jobs/{id}` 及进度 SSE。修改类接口沿用本地调用约束。现有 `/updates/dictionary` 与 `/pack` 接口兼容委托给新服务，前端按数据集显示版本、数据时间、检查时间、上次成功与下次检查。

## 8. 分阶段实施与验收

**第一阶段：安装一致性与版本元数据。**

扩展 `dictionary.merge()` 的表覆盖与数据集版本比较；解决旧连接、整库回退、本地覆盖层、完整 schema 验证与备份；将打包改为一致性快照；为各数据集补齐 manifest 和 generation。验收覆盖首次安装、升级、数据集混合新旧版本、本地回填、并发读写、提交失败回滚、安装后立即读取新版。

**第二阶段：统一持久任务服务。**

实现状态库、安装收据、执行租约、适配器、CLI 和状态接口；先接 GTFS、站名、新旧车次。验收覆盖每个阶段中断后恢复、同任务去重、跨进程争用、403/429/超时退避、下载损坏、无变化不重导入与跨库状态恢复。

**第三阶段：集中构建与客户端调度。**

接入 EMU/OSM、机位增量步骤、质量报告和不可变发布；按端接入自动检查与恢复。轨网验证增加端点引用、正里程、站点覆盖/连通性和固定路线回归；机位验证原文哈希、证据跨度与标注失效；实际后台执行在设备上验证。当前已存在 iOS workflow 仅由 `workflow_dispatch` 触发，新增数据构建流程需单独配置。

**第四阶段：查询结果持久缓存。**

优先接入图定经停、车次身份、车辆详情与有日期的交路快照。缓存键包含 source、adapter/schema revision、运行日期、规范实体、区间与影响结果的模式；带鉴权数据按配置摘要隔离。持久缓存保存结构化源结果，限制体积和保留期，恢复时核对原始 TTL。验收重启后命中、跨日期隔离、过期不冒充新采样、接口空结果/错误分类和缓存容量回收。

## 9. 本次验证及代码入口

本次运行了现有整库更新测试 **3 项**、`tests.test_github_updates` **14 项**，共 **17 项通过**。上述三类问题通过额外临时库实验核实，实验只操作临时数据库。现有测试覆盖的正常路径与安装扩展所需的中断/并发场景应分别评估。

主要入口：

- 数据访问：[dict.py](../backend/app/data/dict.py)、[rail_graph.py](../backend/app/data/rail_graph.py)、[emu_archive.py](../backend/app/data/emu_archive.py)、[train_db.py](../backend/app/data/train_db.py)。
- 在线工具：[registry.py](../backend/app/tools/registry.py)、[_rt12306.py](../backend/app/tools/_rt12306.py)、[ticket_snapshot.py](../backend/app/tools/ticket_snapshot.py)、[live_12306.py](../backend/app/rail_code/live_12306.py)。
- 更新与生命周期：[dictionary.py](../backend/app/updates/dictionary.py)、[data_pack.py](../backend/app/updates/data_pack.py)、[github.py](../backend/app/updates/github.py)、[dictionary_updates.py](../backend/app/api/dictionary_updates.py)、[main.py](../backend/app/main.py)。
- 构建与发布：[mirror_dict.py](../scripts/mirror_dict.py)、[build_osm_rail_graph.py](../scripts/build_osm_rail_graph.py)、[import_emu_archive.py](../scripts/import_emu_archive.py)、[publish_data_pack.sh](../scripts/release/publish_data_pack.sh)。
- 客户端：[UpdateTasks.kt](../android/app/src/main/java/org/openrailfanai/app/UpdateTasks.kt)、[UpdateSettingsSection.kt](../android/app/src/main/java/org/openrailfanai/app/UpdateSettingsSection.kt)、[BundledDictionary.java](../android/app/src/main/java/org/openrailfanai/app/BundledDictionary.java)、[ios_server.py](../ios/python/ios_server.py)。
