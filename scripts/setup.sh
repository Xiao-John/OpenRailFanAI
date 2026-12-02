#!/usr/bin/env bash
# RailFanAI 一键快速配置环境并启动对话页面。
#
# 作用：
#   1) 选择 Python >= 3.10（首选 3.12）并创建虚拟环境、安装依赖
#   2) 确保根目录 .env 存在（无则从 .env.example 复制）
#   3) 运行离线回归自检（清单与分类见 backend/tests/run_all.sh --list）
#   4) 启动后端 http://127.0.0.1:8000，并自动打开对话页面
#
# 说明：
#   - 若 .env 已配置 LLM_API_KEY -> 使用真实模型整链联调
#   - 若无 Key                  -> 自动改用 LLM_MOCK=true（无 Key 也可整链演示）
#   - 实时数据源（12306 / rail.re）需中国境内网络，不可达时会如实降级
#   - 端口被占用时会提示，可先用 PORT=8001 bash scripts/setup.sh 换端口
#   - 依赖：python3(>=3.10)、venv、网络（pip 安装）；可自动打开浏览器
#   - 离线数据预热见 scripts/prewarm.sh；文档索引见 docs/README.md
#
# 用法：
#   bash scripts/setup.sh                 # 在仓库根目录下运行
#   PORT=8001 bash scripts/setup.sh       # 自定义端口
#   SKIP_TESTS=1 bash scripts/setup.sh    # 跳过测试自检（快速启动）
#
# —— 导出版本特有说明 ——
#   **本仓库不含任何密钥**（.env 不入库）。首次运行时会引导你导入 LLM Key，
#   共有四种方式（交互输入 / --api-key 参数 / LLM_API_KEY 环境变量 / 直接编辑 .env）。
#   无 Key 也能启动并整链演示（自动 LLM_MOCK=true）；要连真实模型必须导入 Key。
#   仅检查配置而不启动：bash scripts/setup.sh --check-key
#   特别注意：**不要**把含密钥的 .env 提交或随包分发（脚本会做一次兜底扫描提醒）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$ROOT/backend"
ENV_FILE="$ROOT/.env"
LOG_FILE="$ROOT/.setup-uvicorn.log"
PORT="${PORT:-8000}"
SKIP_TESTS="${SKIP_TESTS:-0}"
UVID=""                       # 预初始化，避免 set -u 误报

echo "==> [1/5] 创建虚拟环境并安装依赖"
# 选择 Python：优先 3.12/3.11/3.10，回退系统 python3（需 >= 3.10）
# 3.9 的 TLS 指纹会被 12306 反爬拦截，故强制要求 >= 3.10
PYTHON_BIN=""
for candidate in \
  "$(brew --prefix python@3.12 2>/dev/null)/bin/python3.12" \
  "$(brew --prefix python@3.11 2>/dev/null)/bin/python3.11" \
  "$(brew --prefix python@3.10 2>/dev/null)/bin/python3.10" \
  "$(command -v python3.12 2>/dev/null)" \
  "$(command -v python3.11 2>/dev/null)" \
  "$(command -v python3.10 2>/dev/null)" \
  "$(command -v python3 2>/dev/null)"; do
  if [ -x "$candidate" ]; then PYTHON_BIN="$candidate"; break; fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo "    [错误] 未找到 Python。请先安装 Python >= 3.10（brew install python@3.12）"
  exit 1
fi

PY_VER="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
PY_OK="$("$PYTHON_BIN" -c 'import sys; print(1 if sys.version_info >= (3,10) else 0)')"
if [ "$PY_OK" != "1" ]; then
  echo "    [错误] 需要 Python >= 3.10（当前 ${PY_VER}）。"
  echo "       12306 反爬会拦截 3.9 的 TLS 指纹；请运行: brew install python@3.12 && bash scripts/upgrade_python.sh"
  exit 1
fi
echo "    使用 Python $PY_VER ($PYTHON_BIN)"

if [ -x "$BACKEND/.venv/bin/python" ]; then
  echo "    复用已有虚拟环境 backend/.venv（如需重建：rm -rf backend/.venv 后重跑）"
else
  "$PYTHON_BIN" -m venv "$BACKEND/.venv"
fi
cd "$BACKEND"

# ---------------------------------------------------------------------------
# pip 镜像：默认走清华源。
#
# 为什么默认开：境内直连 PyPI 常常极慢甚至中途停滞（本项目实测过多次），
# 而 setup.sh 的这几步没有任何进度提示时，用户只会看到"卡死"。
# **只通过命令行参数传入**，不写 ~/.pip/pip.conf、不改全局配置 —— 即"临时生效"，
# 不影响你机器上的其它项目。要用官方源：PIP_INDEX= bash scripts/setup.sh
# 换别的镜像：PIP_INDEX=https://mirrors.aliyun.com/pypi/simple bash scripts/setup.sh
# ---------------------------------------------------------------------------
PIP_INDEX="${PIP_INDEX-https://pypi.tuna.tsinghua.edu.cn/simple}"

_pip() {
  if [ -n "$PIP_INDEX" ]; then
    "$BACKEND/.venv/bin/python" -m pip "$@" -i "$PIP_INDEX" --timeout 30 --retries 3
  else
    "$BACKEND/.venv/bin/python" -m pip "$@" --timeout 30 --retries 3
  fi
}

if [ -n "$PIP_INDEX" ]; then
  echo "    pip 源：${PIP_INDEX}（临时生效，未写入 pip.conf；用 PIP_INDEX= 可切回官方源）"
else
  echo "    pip 源：PyPI 官方源"
fi

# 刻意**不加 -q**：这几步是首次运行最容易"看起来卡死"的地方，
# 必须让用户看到 pip 在下载还是在回溯求解。
if ! _pip install --upgrade pip; then
  echo "    [错误] pip 自身升级失败。可换源重试：PIP_INDEX=https://mirrors.aliyun.com/pypi/simple bash scripts/setup.sh"
  exit 1
fi

if ! _pip install -r requirements.txt; then
  echo
  echo "    [错误] 依赖安装失败（上方为 pip 的原始输出）。"
  echo "       常见原因：网络到源不可达；或依赖版本约束冲突。"
  echo "       换源重试：PIP_INDEX=https://mirrors.aliyun.com/pypi/simple bash scripts/setup.sh"
  echo "       走官方源：PIP_INDEX= bash scripts/setup.sh"
  exit 1
fi

# 单独装、且**必须 --no-deps**：mcp-server-12306 声明的 pydantic-settings 要求
# pydantic>=2，与本项目的 pydantic<2（Android 硬约束）不可同时满足 ——
# 放进同一个解析集合会让 pip 长时间回溯，甚至直接 ResolutionImpossible。
# 其真正用到的 httpx2/aiofiles/pytz 已在 requirements.txt 里显式列出。
# 详见 backend/requirements-nodeps.txt。
if ! _pip install --no-deps -r requirements-nodeps.txt; then
  echo "    [错误] mcp-server-12306（12306 实时查询库）安装失败，上方为原始输出"
  exit 1
fi
echo "    依赖安装完成"

echo "==> [1.5/5] 预热离线/静态数据（兜底数据，避免首个请求触发下载）"
bash "$ROOT/scripts/prewarm.sh" || echo "    [警告] 预热未完全成功；相关查询会如实提示数据未就绪"

echo "==> [1.6/5] 构建本地数据字典（里程/车站档案/离线时刻；失败不阻塞启动）"
# 为什么要本地化：里程与车站档案此前是能力空白；GTFS（周更）与黄河铁路网客运里程表
# 都是"字典类"数据，本地化后毫秒级可查，且把请求路径从个人站点上摘下来（见 docs/source-expansion.md）。
# 失败不阻塞：缺字典时 rail.mileage 会明确提示如何构建，train.schedule 仍走 12306 实时链路。
PYTHONPATH=backend "$BACKEND/.venv/bin/python" "$ROOT/scripts/mirror_dict.py" --all \
  || echo "    [警告] 本地字典未构建成功；rail.mileage 会提示先运行 scripts/mirror_dict.py --all"

echo "==> [2/5] 确保 .env 存在"
if [ ! -f "$ENV_FILE" ]; then
  cp "$ROOT/.env.example" "$ENV_FILE"
  echo "    已从 .env.example 生成 ${ENV_FILE}（导出包不含任何密钥，下一步会引导导入）"
else
  echo "    $ENV_FILE 已存在，保留现有配置"
fi

# ---------------------------------------------------------------------------
# [2.5/5] 导入 LLM Key（**仅导出版本包含此段**）
#
# 为什么导出包需要这一步：仓库分发的版本**不包含任何密钥**（.env 被 gitignore，
# 历史上也从未提交过）。没有 Key 时服务仍能启动并整链演示（自动 LLM_MOCK=true），
# 但要连真实模型就必须先导入 Key。
#
# 四种导入方式（任选其一）：
#   1) 交互：直接运行本脚本，在这里粘贴（输入不回显、不写进 shell 历史）
#   2) 参数：bash scripts/setup.sh --api-key <你的Key>
#   3) 环境变量：LLM_API_KEY=<你的Key> bash scripts/setup.sh
#   4) 手工：编辑根目录 .env
# 额外：bash scripts/setup.sh --check-key   # 只检查是否已配置，不启动服务
# ---------------------------------------------------------------------------
_write_env_key() {
  # $1 = key。拒绝会改变 dotenv 结构/语义的字符，再用「先删后写」保证幂等。
  local key="$1" tmp forbidden
  for forbidden in $'\n' $'\r' "'" '"' '$' '`' "\\"; do
    if [[ "$key" == *"$forbidden"* ]]; then
      echo "    [错误] LLM_API_KEY 含不支持的换行、引号或 shell 元字符，未写入 .env" >&2
      return 1
    fi
  done
  tmp="$(mktemp)"
  grep -v -E '^[[:space:]]*LLM_API_KEY=' "$ENV_FILE" >"$tmp" || true
  printf 'LLM_API_KEY=%s\n' "$key" >>"$tmp"
  mv "$tmp" "$ENV_FILE"
  chmod 600 "$ENV_FILE" 2>/dev/null || true
  export LLM_API_KEY="$key"
}

_key_status() {
  # 输出 "ok" / "missing"；系统环境优先于 .env，占位符视为未配置。
  local k
  if [ "${LLM_API_KEY+x}" = "x" ]; then
    k="$LLM_API_KEY"
  else
    k="$(grep -E '^[[:space:]]*LLM_API_KEY=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true)"
    k="${k#"${k%%[![:space:]]*}"}"
    k="${k%"${k##*[![:space:]]}"}"
    case "$k" in
      \'*\'|\"*\") k="${k:1:${#k}-2}" ;;
    esac
  fi
  if [[ -z "$k" || "$k" =~ ^[[:space:]]*$ ]] || [ "$k" = "your-api-key-here" ]; then
    echo "missing"
  else
    echo "ok"
  fi
}

_scan_stray_keys() {
  # 兜底：确认仓库内没有把 Key 写进会被提交的文件
  local hits
  hits="$(grep -rlE 'sk-[A-Za-z0-9_-]{16,}' --exclude-dir=.venv --exclude-dir=.git \
            --exclude-dir=__pycache__ --exclude-dir=data "$ROOT" 2>/dev/null | head -5 || true)"
  if [ -n "$hits" ]; then
    echo "    [警告] 在以下文件中发现疑似 API Key 明文，请勿提交/分发这些文件："
    printf '        %s\n' $hits
  fi
}

# ---- 命令行参数解析（--check-key / --api-key <你的Key>）----
_CLI_KEY=""
_CHECK_ONLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --check-key) _CHECK_ONLY=1; shift ;;
    --api-key)   _CLI_KEY="${2:-}"; shift 2 ;;
    --api-key=*) _CLI_KEY="${1#--api-key=}"; shift ;;
    *) shift ;;
  esac
done

if [ -n "$_CLI_KEY" ]; then
  _write_env_key "$_CLI_KEY"
  echo "    已写入 LLM_API_KEY（来自 --api-key）；${ENV_FILE} 权限已收紧为 600"
fi

if [ "$_CHECK_ONLY" = "1" ]; then
  _scan_stray_keys
  if [ "$(_key_status)" = "ok" ]; then
    echo "[OK] LLM_API_KEY 已配置（真实模型可用）"
  else
    echo "[提示] 尚未配置 LLM_API_KEY —— 服务仍可启动，但会走 LLM_MOCK=true（确定性演示）"
    echo "       导入方式见本脚本 [2.5/5] 段注释，或查看 docs/run.md §1"
  fi
  exit 0
fi

if [ "$(_key_status)" = "ok" ]; then
  echo "    LLM_API_KEY 已配置（来自 .env 或环境变量）"
else
  echo
  echo "    未检测到 LLM_API_KEY。可任选一种方式导入（按 Enter 跳过，稍后也能补）："
  echo "      · 直接粘贴 Key（输入不回显）"
  echo "      · 或先跳过：无 Key 时可整链演示（自动 LLM_MOCK=true），但要真实模型必须导入"
  if [ -t 0 ]; then
    printf '    LLM_API_KEY: '
    read -rs _INPUT_KEY || true
    echo
    if [ -n "${_INPUT_KEY:-}" ]; then
      _write_env_key "$_INPUT_KEY"
      echo "    已写入 ${ENV_FILE}（权限 600）"
    else
      echo "    已跳过；稍后可：bash scripts/setup.sh --api-key <你的Key>  或编辑 .env"
    fi
  else
    echo "    （非交互终端：跳过输入。可用 bash scripts/setup.sh --api-key <你的Key>）"
  fi
fi

_scan_stray_keys


echo "==> [3/5] 运行全部测试（自检，27 套；跑完再汇总）"
if [ "$SKIP_TESTS" = "1" ]; then
  echo "    SKIP_TESTS=1，已跳过"
else
  cd "$BACKEND"
  bash tests/run_all.sh
fi

echo "==> [4/5] 启动后端 http://127.0.0.1:$PORT"

# 端口占用检查：避免"静默启动失败 + 健康检查误判成功"
if command -v lsof >/dev/null 2>&1; then
  OCCUPIED="$(lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null | head -1 || true)"
  if [ -n "$OCCUPIED" ]; then
    echo "    [警告] 端口 ${PORT} 已被占用（PID ${OCCUPIED}）。"
    echo "       该端口上可能已有一个 RailFanAI 实例（内容可能为旧代码）。"
    if curl -sf --max-time 3 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
      echo "       检测到 /health 可用 —— 直接复用现有服务，不再另起进程。"
      echo
      echo "[OK] 服务已在运行：http://127.0.0.1:${PORT}  (PID=${OCCUPIED})"
      echo "   如需重启加载新代码：kill ${OCCUPIED} && bash scripts/setup.sh"
      if command -v open >/dev/null 2>&1; then open "http://127.0.0.1:$PORT/"; fi
      exit 0
    fi
    echo "       如需换端口：PORT=$((PORT + 1)) bash scripts/setup.sh"
    exit 1
  fi
else
  echo "    （未找到 lsof，跳过端口占用检查）"
fi

# 后端 Settings 使用 python-dotenv 把根目录 .env 当数据读取；绝不交给 Bash 解释执行。
# PORT 仍以命令行/系统环境为准，其余应用配置由后端从同一 .env 加载。
export PORT

# 无 Key -> 自动走 Mock（保证能整链演示）；系统环境变量优先于 .env。
if [ "$(_key_status)" = "ok" ]; then
  export LLM_MOCK="false"
else
  export LLM_MOCK="true"
  echo "    未检测到 LLM_API_KEY，已自动启用 LLM_MOCK=true"
fi
cd "$BACKEND"
PYTHONPATH=. "$BACKEND/.venv/bin/uvicorn" app.main:app --host 127.0.0.1 --port "$PORT" >"$LOG_FILE" 2>&1 &
UVID=$!

echo "==> [5/5] 等待服务就绪并打开页面 http://127.0.0.1:$PORT/"
READY=0
for i in $(seq 1 30); do
  # 进程若已退出（如启动报错），立即失败而不是空等到超时
  if ! kill -0 "$UVID" 2>/dev/null; then
    echo "    [错误] 进程已退出，请查看日志：$LOG_FILE"
    tail -n 20 "$LOG_FILE" 2>/dev/null || true
    exit 1
  fi
  if curl -sf --max-time 3 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done

if [ "$READY" != "1" ]; then
  echo "    [错误] 服务未就绪，请查看 $LOG_FILE"
  tail -n 20 "$LOG_FILE" 2>/dev/null || true
  kill "$UVID" 2>/dev/null || true
  exit 1
fi
echo "    服务已就绪"

if command -v open >/dev/null 2>&1; then
  open "http://127.0.0.1:$PORT/"
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "http://127.0.0.1:$PORT/"
else
  echo "    请手动打开：http://127.0.0.1:$PORT/"
fi

echo
echo "[OK] 完成。服务运行中：http://127.0.0.1:$PORT  (PID=$UVID)"
echo "   停止：kill $UVID    日志：$LOG_FILE"
