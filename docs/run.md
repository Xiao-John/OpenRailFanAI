# 运行与发布指南

## 1. 本地运行后端

```bash
bash scripts/setup.sh
```

默认监听 `http://127.0.0.1:8000/`（可用 `PORT=8001` 修改）。模型供应商与 API Key 可在 App/网页设置中配置，或通过本地 `.env` 提供（切勿提交 `.env`）。

## 2. 运行测试

```bash
cd backend
PYTHONPATH=. .venv/bin/python -m unittest tests.test_rail_news tests.test_route_explorer tests.test_route_spots
PYTHONPATH=. .venv/bin/python tests/test_rail_lore.py
PYTHONPATH=. .venv/bin/python tests/test_card_curation.py
PYTHONPATH=. .venv/bin/python tests/test_data_pack_update.py
PYTHONPATH=tests:. .venv/bin/python -m unittest tests/test_agent_v2_runtime.py tests/test_memory_advanced.py tests/test_data_sync.py
```

新闻测试使用固定页面样本和独立临时数据库，覆盖来源超时、缓存跨进程重读、并发查询、过期、刷新、直接指令与模型卡片筛选。运行中的后端也可以直接查询。

```bash
curl -G http://127.0.0.1:8000/api/rail-news --data-urlencode channel=notice --data-urlencode keyword=成都 --data-urlencode limit=5
curl -G http://127.0.0.1:8000/api/rail-route --data-urlencode mode=compare --data-urlencode from_station=北京南 --data-urlencode to_station=上海虹桥 --data-urlencode via_stations=南京南 --data-urlencode line_name=京沪高铁
```

新闻来源按栏目并行读取。`channel` 支持 `all`、`report`、`notice`，`limit` 取 1 到 20，`refresh=true` 跳过 15 分钟缓存。每个来源的 `state` 为 `live`、`cached`、`stale` 或 `failed`。单个来源异常时，先看 `feeds` 区分来源失败和没有匹配标题。默认在 `data_state.db` 的 `rail_news_snapshot` 表保存每个来源最近一次读取的公共标题、日期与链接。机位接口 `POST /api/rail-route/spots` 接收车站数组 `stations`、可选线路数组 `lines` 和数量上限 `limit`。

## 3. Android 构建与测试

```bash
export JAVA_HOME="$PWD/.android-build/jdk17/Contents/Home"
export ANDROID_HOME="$PWD/.android-build/sdk"
export GRADLE_USER_HOME="$PWD/.android-build/gradle-home"

# 单元测试 + Release Kotlin 编译
(cd android && "$PWD/../.android-build/gradle-8.11.1/bin/gradle" :app:testDebugUnitTest :app:compileReleaseKotlin --no-daemon)

# 打包带离线数据库的正式签名 APK
bash scripts/android/build.sh -PincludeDict=true assembleRelease
```

联网设备测试需使用带有轨网和机位表的词典。以下命令从仓库根目录运行，设备上会新建测试对话。只传 `bundledRouteQuery` 时仅执行离线径路与机位查询。

```bash
bash scripts/android/build.sh -PincludeDict=true :app:assembleDebug :app:assembleDebugAndroidTest
adb install -r android/app/build/outputs/apk/debug/app-debug.apk
adb install -r android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
adb shell am instrument -w -e liveRailwayQuery true -e bundledRouteQuery true \
  -e class org.openrailfanai.app.RailFeaturesDeviceTest \
  org.openrailfanai.app.debug.test/androidx.test.runner.AndroidJUnitRunner
```

## 4. 独立数据包与 App 发布（解耦）

- **仅更新离线数据库**（`dict.db.gz` + `manifest.json`，不抢占 `Latest`）：
  ```bash
  bash scripts/release/publish_data_pack.sh data-YYYYMMDD-1
  ```
- **发布新 App 版本**：更新根目录 `VERSION`，打 `vX.Y.Z` 标签，构建正式签名 APK 后发布到 GitHub Releases（设为 `Latest`）。
