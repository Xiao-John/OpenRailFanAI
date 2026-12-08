# 运行与发布指南

## 1. 本地运行后端

```bash
bash scripts/setup.sh
```

默认监听 `http://127.0.0.1:8000/`（可用 `PORT=8001` 修改）。模型供应商与 API Key 可在 App/网页设置中配置，或通过本地 `.env` 提供（切勿提交 `.env`）。

## 2. 运行测试

```bash
cd backend
PYTHONPATH=. .venv/bin/python tests/test_rail_lore.py
PYTHONPATH=. .venv/bin/python tests/test_card_curation.py
PYTHONPATH=. .venv/bin/python tests/test_data_pack_update.py
PYTHONPATH=tests:. .venv/bin/python -m unittest tests/test_agent_v2_runtime.py tests/test_memory_advanced.py tests/test_data_sync.py
```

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

## 4. 独立数据包与 App 发布（解耦）

- **仅更新离线数据库**（`dict.db.gz` + `manifest.json`，不抢占 `Latest`）：
  ```bash
  bash scripts/release/publish_data_pack.sh data-YYYYMMDD-1
  ```
- **发布新 App 版本**：更新根目录 `VERSION`，打 `vX.Y.Z` 标签，构建正式签名 APK 后发布到 GitHub Releases（设为 `Latest`）。
