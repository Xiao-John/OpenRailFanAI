"""FastAPI 应用入口。

- /health 健康检查
- /api/chat Main Agent v2 / LM 兼容流水线
- 根路径 "/" 托管前端静态页面（frontend/），可直接打开对话界面。

无需登录：对话匿名可用（不引入账户与计费，数据与模型调用全部按需进行）。
"""
from __future__ import annotations

import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.error_journal import record_error
from app.metrics import snapshot as metrics_snapshot

_log = logging.getLogger("railfan.main")

settings = get_settings()


def app_version() -> str:
    """应用版本 —— 唯一来源是仓库根的 VERSION 文件。

    为什么不让前端硬编码：以前界面写死 "v0.6"，而 Android 包的版本是另一个号，
    同时出现两个互不相干的版本号，用户根本无从判断自己装的是哪一版。
    读不到就如实返回 "dev"（从源码直接跑的自建部署就该显示 dev），不要编一个号。
    """
    try:
        v = (Path(__file__).resolve().parents[2] / "VERSION").read_text(encoding="utf-8").strip()
        return v or "dev"
    except OSError:
        return "dev"


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Release query work before closing its HTTP and model connections."""
    if settings.allow_remote_access:
        _log.warning("允许非回环访问：接口仍为匿名；请使用可信网络或反向代理鉴权，远端请求可使用服务器模型密钥。命令行覆盖绑定地址时也必须自行落实此边界。")
    if os.environ.get("APP_VARIANT", "main").lower() != "lm" and settings.dict_bundled_db_path:
        import asyncio
        from app.updates.dictionary import sync_bundled, run_io
        from app.data.dict import db_path, BACKEND
        try:
            bundled = Path(settings.dict_bundled_db_path)
            await run_io(sync_bundled, bundled if bundled.is_absolute() else BACKEND / bundled, db_path())
        except Exception as error:
            _log.warning("包内词典合并未完成，保留原词典：%s", type(error).__name__)
    data_task = None
    if os.environ.get('APP_VARIANT', 'main').lower() != 'lm':
        import asyncio
        from app.data_sync.service import Service, configured_paths
        from app.data_sync.store import DATASETS
        target, state = configured_paths()
        updater = Service(target,state,interval_s=getattr(settings,'data_update_interval_s',86400))
        _app.state.data_sync = updater
        automatic = ()
        if getattr(settings,'data_auto_update_enabled',False):
            automatic = tuple(n.strip() for n in settings.data_auto_update_datasets.split(',') if n.strip())
            if any(n not in DATASETS for n in automatic):
                raise ValueError('DATA_AUTO_UPDATE_DATASETS 包含未知数据集')
        data_task = asyncio.create_task(updater.serve(automatic))
    try:
        yield
    finally:
        if data_task is not None:
            data_task.cancel()
            await asyncio.gather(data_task,return_exceptions=True)
            del _app.state.data_sync
        from app.tools.registry import close_queries
        from app.tools._rt12306 import close_query_flights
        from app.llm.client import shutdown_clients
        from app.tools._http import aclose_client
        from app.memory_v2.automatic import shutdown as close_memory_jobs

        for close in (close_memory_jobs, close_queries, close_query_flights, shutdown_clients, aclose_client):
            try:
                await close()
            except Exception as error:
                _log.warning("后端资源关闭失败：%s", type(error).__name__)


app = FastAPI(
    title="OpenRailFanAI",
    version=app_version(),
    lifespan=_lifespan,
    # 生产环境默认不暴露接口文档（/docs 会完整列出接口面，且无鉴权），
    # 需要时显式打开 ENABLE_API_DOCS=true 并置于内网/鉴权之后。
    docs_url="/docs" if (settings.enable_api_docs and not settings.is_production) else None,
    redoc_url=None,
    openapi_url="/openapi.json" if (settings.enable_api_docs and not settings.is_production) else None,
)

# 默认仅同源；桌面调试需要跨源时显式配置来源白名单。
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_allowed_origins.split(",") if origin.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 静态资源压缩（前端未压缩约 130 KB）。
# 回环（Android 一体化）上省下的是"几十微秒"，真正受益的是**局域网部署**：
# 手机连桌面后端跑 WebView 时，第一个页面加载要传 130 KB。
# ⚠️ SSE（text/event-stream）在 Starlette 的排除名单里，不会被压 —— 流式不受影响。
app.add_middleware(GZipMiddleware, minimum_size=1024)


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    entry = record_error(
        exc,
        source=f"http:{request.method} {request.url.path}",
        category="internal",
        user_message="服务内部异常，请查看错误详情日志。",
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": f"服务内部异常（{entry['error_id']}：{entry['exc_type']}）",
            "error_id": entry["error_id"],
            "error_type": entry["exc_type"],
            "error_category": "internal",
            "error_detail": entry["detail"],
        },
    )


@app.get("/health")
def health() -> dict:
    """健康检查。"""
    return {
        "status": "ok",
        "version": app_version(),
        "llm_ready": settings.llm_ready,
        "model": settings.llm_model,
        "auth": "disabled",   # 不需要登录
    }


@app.get("/api/version")
def version() -> dict:
    """应用版本（前端「关于」显示它；Android 包会优先读打包时写入的 build.json）。"""
    return {"version": app_version()}


@app.get("/api/metrics")
def metrics() -> dict:
    """进程内脱敏性能快照；不含用户文本、密钥、URL 或原始异常。"""
    if not settings.metrics_enabled:
        raise HTTPException(status_code=404, detail="指标接口已关闭")
    return metrics_snapshot()


def _include_routes() -> None:
    from app.api.chat import router as chat_router
    from app.api.diagnostics import router as diagnostics_router
    from app.api.providers import router as providers_router

    app.include_router(chat_router, prefix="/api")
    app.include_router(diagnostics_router, prefix="/api")
    app.include_router(providers_router, prefix="/api")
    if os.environ.get("APP_VARIANT", "main").lower() != "lm":
        from app.api.capability_stream import router as capability_stream_router
        app.include_router(capability_stream_router, prefix="/api")
        from app.api.workbench import router as workbench_router
        from app.api.raillog import router as raillog_router
        from app.api.ocr import router as ocr_router
        app.include_router(workbench_router, prefix="/api")
        app.include_router(raillog_router, prefix="/api")
        app.include_router(ocr_router, prefix="/api")
        from app.api.rail_code import router as rail_code_router
        app.include_router(rail_code_router, prefix="/api")
        from app.api.fuck_cr import router as fuck_cr_router
        app.include_router(fuck_cr_router, prefix="/api")
        from app.api.agent import router as agent_router
        from app.api.assistant_profile import router as assistant_profile_router
        from app.api.assistant_personality import router as assistant_personality_router
        from app.api.prompt_manifest import router as prompt_manifest_router
        app.include_router(assistant_profile_router, prefix="/api")
        app.include_router(assistant_personality_router, prefix="/api")
        app.include_router(prompt_manifest_router, prefix="/api")
        from app.api.memory_summary import router as memory_summary_router
        app.include_router(memory_summary_router, prefix="/api")
        from app.api.memory_v2 import router as memory_router
        from app.api.conversation_titles import router as title_router
        app.include_router(title_router, prefix="/api")
        app.include_router(memory_router, prefix="/api")
        app.include_router(agent_router, prefix="/api")
        from app.api.software_updates import router as software_updates_router
        from app.api.dictionary_updates import router as dictionary_updates_router
        from app.api.photo_spots import router as photo_spots_router
        app.include_router(software_updates_router, prefix="/api")
        app.include_router(dictionary_updates_router, prefix="/api")
        from app.api.data_sync import router as data_sync_router
        app.include_router(data_sync_router, prefix="/api")
        app.include_router(photo_spots_router, prefix="/api")
    if os.environ.get("APP_VARIANT", "main").lower() == "lm":
        from app.api.local_model import router as local_model_router

        app.include_router(local_model_router, prefix="/api")


_include_routes()


# 前端静态托管：默认取仓库根目录下的 frontend/（含 index.html）；
# 打包分发（Android/PyInstaller）时仓库结构不存在，用 FRONTEND_DIR 指定解包后的目录。
_frontend_dir = (
    Path(settings.frontend_dir).expanduser()
    if settings.frontend_dir
    else Path(__file__).resolve().parents[2] / "frontend"
)
if _frontend_dir.is_dir():

    class _NoCacheStatic(StaticFiles):
        """静态资源默认加 `no-cache`（回源校验）。

        为什么必须加：这套前端是**无构建步骤**的（每次安装/更新都是直接替换文件），
        而 URL 跨安装**完全不变**（Android 上端口是刻意固定的，为的是保住本机状态）。
        没有 `Cache-Control` 时浏览器/WebView 会按启发式规则自行缓存，
        于是"我明明重装了、界面却没变"——实测重装后看不到刚修好的界面就是这类问题。
        `no-cache` 是"每次都要回源校验"（不是禁用缓存），本地回环上代价可以忽略。

        分级缓存走 `/v/<stamp>/` 前缀（见 `_versioned_asset`）：只有**带版本戳**的
        URL 才给 `immutable` 长缓存，无戳的依旧回源校验 —— 这样"改了文件却没改版本号"
        不会拿到旧内容。

        顺带：APK 版本的 "关于" 卡片会显示构建标记（打包时写入的 build.json），
        用来直接确认"装的到底是哪一次的包"。
        """

        def file_response(self, *args, **kwargs):      # type: ignore[no-untyped-def]
            resp = super().file_response(*args, **kwargs)
            resp.headers["Cache-Control"] = "no-cache"
            return resp

    _static = _NoCacheStatic(directory=str(_frontend_dir), html=True)

    _IMMUTABLE = "public, max-age=31536000, immutable"
    _ASSET_REF_RE = re.compile(r'(?P<attr>src|href)="\./(?P<rel>src/[^"?#]+)"')

    def _frontend_stamp() -> str:
        """前端资源版本戳 = `index.html` 与 `src/**` 里**最新的 mtime**（纳秒十六进制）。

        为什么不用 `VERSION`：VERSION 只在发版时变，而开发时改了 JS 却不改版本号，
        拿它当缓存键会**直接命中旧 JS** —— 本项目已经踩过"重装了、界面却没变"。
        mtime 天然"改了就变"，且不需要引入构建步骤。6 次 stat ≈ 几十微秒，不做缓存。
        """
        newest = 0
        for p in [_frontend_dir / "index.html", *(_frontend_dir / "src").rglob("*")]:
            try:
                newest = max(newest, p.stat().st_mtime_ns)
            except OSError:
                continue
        return f"{newest:x}"

    def _stamp_entry_assets(html: str) -> str:
        """把首页里的入口资源（`./src/xxx.js`）指向带版本戳的 URL。"""
        stamp = _frontend_stamp()
        return _ASSET_REF_RE.sub(
            lambda m: f'{m.group("attr")}="./v/{stamp}/{m.group("rel")}"', html
        )

    @app.get("/", response_class=HTMLResponse)
    @app.get("/index.html", response_class=HTMLResponse)
    def _index_html() -> HTMLResponse:
        """首页：**始终** `no-cache`（回源只读一次本地文件），入口资源带版本戳。"""
        raw = (_frontend_dir / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(_stamp_entry_assets(raw), headers={"Cache-Control": "no-cache"})

    @app.get("/v/{stamp}/{path:path}")
    async def _versioned_asset(stamp: str, path: str, request: Request):
        """带版本戳的前端资源（长缓存）。

        为什么用**路径前缀**而不是给入口加 `?v=`：前端是无构建的 ES 模块图
        （main.js → pages.js → store.js…）。`?v=` 只挂在入口那一个 URL 上，
        被 `import` 的模块拿不到版本号，分级缓存会只对 5 个文件里的 1 个生效；
        而 `/v/<stamp>/src/main.js` 里的相对导入（`./store.js`）会**自动继承**前缀，
        5 个模块一起进长缓存，一行 JS 都不用改写。

        只放行 `src/` 下的资源：这个前缀是给"长缓存"用的，能给它加戳的只有前端资源；
        不限制的话 `index.html` 一类也会走上 immutable（一旦被谁缓存一年就很麻烦）。
        路径安全交给 `StaticFiles.lookup_path`（realpath + commonpath 校验）。
        """
        if not path.startswith("src/"):
            raise HTTPException(status_code=404)
        scope = dict(request.scope)
        scope["path"] = "/" + path
        resp = await _static.get_response(path, scope)
        # 戳对得上 = 内容与首页同代 → 可以长缓存；对不上（旧页面里的旧 URL）仍按回源处理
        resp.headers["Cache-Control"] = _IMMUTABLE if stamp == _frontend_stamp() else "no-cache"
        return resp

    app.mount("/", _static, name="frontend")
else:
    # 不静默失败：打错路径时表现为"主页 404 但 /api 正常"，很难排查
    logging.getLogger("railfan.main").warning(
        "前端静态目录不存在：%s（主页将 404；打包场景请设置 FRONTEND_DIR）", _frontend_dir
    )
