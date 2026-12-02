"""OpenAI 兼容 LLM 客户端（多供应商 + 双 API 方言）。

对外暴露：
- chat(...)              普通文本生成
- chat_with_reasoning(...) 生成并返回 (回答, 思考)
- stream_completion(...) 流式生成，逐块产出 (kind, text)
- chat_structured(...)   结构化输出（意图分类、槽位抽取）
- get_client(...)        AsyncOpenAI 实例

**方言兼容（社区版核心诉求）**
各家"OpenAI 兼容"实际分两类端点，互不通用：
- `chat_completions` → `POST {base}/chat/completions`
- `responses`        → `POST {base}/responses`
供应商声明 `api="auto"`（默认）时：先按 Chat Completions 发；若上游明确表示
**端点不存在**（404/405 或 400 且文案指明 unknown request url / no route），
则改发 Responses 并**把结论按供应商缓存**（同一次进程内不再重复试探）。
`responses` 与 `chat_completions` 的响应结构、usage 字段名都不同，由
`_map_*` / `_usage_tuple` 统一抹平为内部格式。

**参数降级阶梯**
不同网关对新参数的支持度参差（推理模型常拒 `temperature`，部分网关不认
`response_format` 或 `enable_thinking`）。任何一次请求失败后，若能从错误中
定位到"某个可选参数不被支持"，就**丢掉该参数重试**，而不是直接把失败抛给用户。
最多 `_MAX_ATTEMPTS` 次，避免死循环。

**统一约定**：未配置或最终失败时抛 `LLMUnavailable`，由编排层捕获降级为友好提示
（保证 /api/chat 不 500）。诊断文案**不含上游原文**，避免 Key/内网地址外泄。
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import hashlib
import inspect
import os
from dataclasses import asdict, dataclass, field
import json
import logging
import re
import time
from typing import Any, AsyncIterator

import httpx as _httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient, _base_client

from app.config import get_settings
from app.llm.providers import ApiDialect, Provider, resolve_provider
from app.llm.pool import shutdown_clients

_log = logging.getLogger("railfan.llm")
httpx = getattr(_base_client, "httpx2", _httpx)

# ---- 系统角色提示（统一常量，避免各函数逐字重复）----
_SYSTEM_ASSISTANT = "你是 RailFanAI，一位专业、严谨并乐于助人的中国铁路车迷助手。"
_SYSTEM_STRUCTURED = "你是 RailFanAI 的结构化解析器，只输出满足要求的 JSON。"

# 参数降级阶梯：出现其中任意一个即停止重试（防止无限丢参数）
_MAX_ATTEMPTS = 5


# ---- 运行级计费累计（ContextVar 隔离并发请求）----
def _new_metrics_dict() -> dict[str, int | float]:
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "latency_ms": 0.0}


# 默认值**必须是 None**：ContextVar 的 default 在导入时只求值一次，
# 若直接放一个可变 dict，所有上下文会共享同一个对象 —— set() 出去的副本仍指向它，
# 于是在编排层忘记 reset（或直接调用客户端）时，计费会在请求之间串味。
# 惰性创建可保证"每个上下文有自己的 dict"。
_RUN_METRICS: contextvars.ContextVar[dict[str, int | float] | None] = contextvars.ContextVar(
    "llm_run_metrics", default=None
)


# ---- 截断标记（ContextVar 隔离并发请求）----
# 为什么必须显式记录：模型在被长度上限截断时会给出 finish_reason="length"，
# 而应用此前**完全没读这个字段** —— 于是"长回答写到一半断掉"看起来毫无原因。
# 记下来才能如实告知用户，而不是让他以为是自己网络或模型的问题。
_TRUNCATED: contextvars.ContextVar[bool] = contextvars.ContextVar("llm_truncated", default=False)


def mark_truncated() -> None:
    _TRUNCATED.set(True)


def was_truncated() -> bool:
    return bool(_TRUNCATED.get())


def _metrics_ref() -> dict[str, int | float]:
    """取当前上下文的计费 dict，没有就建一个（见上方注释）。"""
    m = _RUN_METRICS.get()
    if m is None:
        m = _new_metrics_dict()
        _RUN_METRICS.set(m)
    return m

# ---- 请求级供应商选择（由 API 层按请求设置，未设置时用配置的默认供应商）----
_ACTIVE_PROVIDER: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "llm_active_provider", default=None
)

# ---- 方言探测结果缓存：cache_key -> "chat_completions" | "responses" ----
_DIALECT_CACHE: dict[str, str] = {}


def reset_run_metrics() -> None:
    _RUN_METRICS.set(_new_metrics_dict())
    _TRUNCATED.set(False)


def get_run_metrics() -> dict[str, int | float]:
    return dict(_metrics_ref())


def set_active_provider(spec: dict[str, Any] | None) -> None:
    """设置本次请求生效的供应商（BYOK）。

    spec 支持的键：provider(id) / model / api_key / base_url / api。
    传 None 或空 dict 表示"用配置里的默认供应商"。
    """
    _ACTIVE_PROVIDER.set(dict(spec) if spec else None)


def current_provider() -> Provider:
    """解析当前生效的供应商（请求级覆盖 > LLM_PROVIDER > 默认）。"""
    spec = _ACTIVE_PROVIDER.get() or {}
    overrides = {
        k: spec.get(k)
        for k in ("api_key", "base_url", "model", "api", "structured_model")
        if spec.get(k)
    }
    try:
        return resolve_provider(spec.get("provider"), overrides)
    except ValueError as e:
        raise LLMUnavailable(str(e)) from e


def provider_label() -> str:
    """当前供应商的可读标识（进日志/流程日志，**不含 Key**）。"""
    try:
        p = current_provider()
    except LLMUnavailable:
        return "-"
    return f"{p.label}({p.id}) · {p.api}"


class LLMUnavailable(RuntimeError):
    """LLM 未配置或调用失败。"""


class ImageInputUnsupported(LLMUnavailable):
    """上游明确拒绝图片输入；调用方可以改用本地 OCR 文本重试。"""


def _image_input_unsupported(e: Exception) -> bool:
    # Authentication, quota, server and malformed-image failures are not evidence
    # that a model lacks vision. Never silently downgrade those to OCR.
    if _status_of(e) not in (400, 422):
        return False
    text = _raw_message(e)
    if any(term in text for term in ("image format", "image mime", "image size", "image too large")):
        return False
    patterns = (
        r"(?:model|endpoint).{0,100}(?:does not support|doesn't support|cannot accept|can't accept|not support).{0,50}(?:image|vision|multimodal)",
        r"(?:image|vision|multimodal)\s+(?:input[s]?\s+)?(?:is |are )?not supported",
        r"unsupported\s+(?:content\s+)?(?:type|input(?:\s+type)?)\s*[:=]?\s*['\"]?(?:image_url|input_image|image)(?:['\"\s,.]|$)",
        r"image_url.{0,20}only supported by certain models",
        r"(?:model|endpoint).{0,60}only supports?\s+(?:plain\s+)?text(?:\s+input)?",
        r"(?:仅支持|只支持)(?:纯)?文本(?:输入|模型)",
        r"(?:模型|端点).{0,40}不支持.{0,20}(?:图片|图像|视觉|多模态)",
    )
    return any(re.search(pattern, text) for pattern in patterns)


class LLMOutputInvalid(LLMUnavailable):
    """**服务是通的，但这次输出不能当结构化结果用**（解析不出 JSON 对象）。

    为什么要与"服务不可用"分开（本地小模型场景的硬需求）：

    - `LLMUnavailable` 的语义是"这个模型这次用不了" → 编排层只能整体降级；
    - 而"模型答了但格式不对"是**可以换一种问法再试**的 —— 决策层还有一条保底路径
      （`intent.classify` + `extract.fill` 两次独立调用，单个任务更简单，小模型更容易过）。
      以前两者混为一谈：一个 2B 模型把 JSON 写成散文，整轮决策就直接降级成规则排版。

    仍是 `LLMUnavailable` 的子类 —— 既有 `except LLMUnavailable` 的降级契约完全不变，
    只是多给调用方一个"还能再抢救一下"的判据。
    """


# ---------------------------------------------------------------- 诊断
def _status_of(e: Exception) -> int | None:
    status = getattr(e, "status_code", None) or getattr(e, "status", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _raw_message(e: Exception) -> str:
    """取上游错误原文（**仅供内部分类使用，绝不外泄/写日志到用户可见处**）。"""
    parts = []
    body = getattr(e, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            parts.append(str(err.get("message") or ""))
            parts.append(str(err.get("code") or ""))
            parts.append(str(err.get("type") or ""))
        elif err:
            parts.append(str(err))
        parts.append(str(body.get("message") or ""))
    elif body:
        parts.append(str(body))
    parts.append(str(e))
    return " ".join(p for p in parts if p).lower()


# 可选参数 → 上游可能用来拒绝它的关键词（参数降级阶梯据此决定丢谁）
_DROPPABLE_PARAMS: dict[str, tuple[str, ...]] = {
    "temperature": ("temperature",),
    "response_format": ("response_format", "response format", "json_object", "json mode",
                        # json_schema 是 response_format 的"加强版"，上游不支持时必须
                        # 能被同一阶梯丢掉（否则会以 LLMUnavailable 结束整轮，而不是降级重试）
                        "json_schema", "json schema", "structured output"),
    "enable_thinking": ("enable_thinking", "thinking", "reasoning_effort", "reasoning effort", "reasoning"),
    "max_tokens": ("max_tokens", "max output", "max_output_tokens", "max tokens"),
    "stream_options": ("stream_options", "include_usage"),
}

# 上游"这个端点不存在"的常见表述（必须与"模型/参数"类错误区分开，见下）
_ENDPOINT_HINTS = (
    "unknown request url", "unknown url", "no route", "unsupported endpoint",
    "endpoint not found", "invalid url", "404 page", "cannot post", "method not allowed",
)
# 出现这些词说明问题在模型名而不是端点 —— 此时绝不可触发方言切换
_MODEL_HINTS = ("model",)
_ROUTE_HINTS = ("url", "route", "endpoint", "path")


def _is_endpoint_missing(e: Exception) -> bool:
    """上游是否表示"该端点不存在"（用于 auto 方言切换）。

    必须把"模型名不存在"排除在外：网关对未知模型常回 404 + `model not found`，
    若据此切换方言，就会多发一次注定失败的请求，并把"模型名写错了"这个
    真实原因盖成"方言不对"，让用户完全找不着北。
    """
    status = _status_of(e)
    if status not in (400, 404, 405):
        return False
    text = _raw_message(e)

    # 提到模型、又没提任何"路由/端点"字样 → 是模型名问题，不是端点问题
    if any(m in text for m in _MODEL_HINTS) and not any(r in text for r in _ROUTE_HINTS):
        return False

    if status == 405:
        return True
    if status == 404 and not text.strip():
        return True          # 空 body 的 404 基本就是路径不对
    return any(h in text for h in _ENDPOINT_HINTS)


def _unsupported_param(e: Exception) -> str | None:
    """从错误中定位"哪个可选参数不被支持"；定位不到返回 None。

    只认 400/422（参数类错误）。要求同时出现**参数名**与否定语义词，
    避免把"温度超范围"这类可修正错误误判成"不支持该参数"而白丢参数。
    """
    status = _status_of(e)
    if status not in (400, 422):
        return None
    text = _raw_message(e)
    negative = ("unsupported", "not support", "unknown", "unrecognized",
                "invalid", "unexpected", "extra fields", "not allowed", "no such")
    if not any(n in text for n in negative):
        return None
    for param, keys in _DROPPABLE_PARAMS.items():
        if any(k in text for k in keys):
            return param
    return None


def _cause_chain(e: Exception, limit: int = 6) -> str:
    """把异常的因果链拼成一行（`←` 连接），便于一眼看出真实原因。

    为什么需要：openai SDK 会把底层错误包装（`APIConnectionError: Connection error.`），
    只看最外层完全无法判断是 DNS、TLS 还是超时 —— 在 Android 上排障时正是如此。
    仅写服务端日志，不进入给用户看的文案。
    """
    parts: list[str] = []
    seen: set[int] = set()
    cur: BaseException | None = e
    while cur is not None and len(parts) < limit and id(cur) not in seen:
        seen.add(id(cur))
        text = str(cur).strip() or "(无描述)"
        parts.append(f"{type(cur).__name__}: {text}")
        cur = cur.__cause__ or cur.__context__
    return ("  ←  " + "  ←  ".join(parts[1:])) if len(parts) > 1 else ""


def _err_diagnostic(e: Exception, *, provider: Provider | None = None, dialect: str = "") -> str:
    """把 OpenAI 相关异常转成**可操作且不含上游原文**的中文诊断。

    安全约束：该文案会被编排层放进 `answer` 与 SSE `error` 事件直达前端，
    而上游异常原文可能带 Key 片段、组织 ID、内网地址或请求头。
    因此这里只保留"状态码级别"的提示，完整原文只写服务端日志。
    """
    # Upstream exception strings/tracebacks may contain echoed credentials.
    _log.warning("LLM 调用失败: type=%s status=%s provider=%s dialect=%s",
                 type(e).__name__, _status_of(e), provider.id if provider else "unknown", dialect)
    status = _status_of(e)
    where = ""
    if provider is not None:
        where = f"供应商「{provider.label}」({provider.id}) 地址 {provider.base_url}"
        if dialect:
            where += f" 方言 {dialect}"
        where += "；"
        if provider.api_key:
            where = where.replace(provider.api_key, "[redacted]")

    if status == 401:
        return f"LLM 鉴权失败(HTTP 401)：{where}API Key 无效或被拒绝 —— 请核对该供应商平台的 Key（详细原因见服务端日志）。"
    if status == 403:
        return f"LLM 拒绝访问(HTTP 403)：{where}Key 无权限或触发风控/地域限制（详细原因见服务端日志）。"
    if status in (400, 404, 405):
        return (
            f"LLM 请求被拒绝(HTTP {status})：{where}常见原因 —— 模型名不正确、"
            "base_url 少写或多写了 /v1、或该供应商不支持所选 API 方言"
            "（可用 API_DIALECT/供应商 api 字段显式指定，详细原因见服务端日志）。"
        )
    if status == 429:
        return f"LLM 限流或额度不足(HTTP 429)：{where}请稍后重试或更换供应商（详细原因见服务端日志）。"
    if status and status >= 500:
        return f"LLM 上游异常(HTTP {status})：{where}供应商侧故障，可稍后重试（详细原因见服务端日志）。"
    if status:
        return f"LLM 返回 HTTP {status}（{where}详细原因见服务端日志）。"
    return f"LLM 调用失败（{where}网络/连接或非 HTTP 错误，详细原因见服务端日志）。"


# ---------------------------------------------------------------- 客户端
class _PublicEndpointTransport(httpx.AsyncBaseTransport):
    """把每次 SDK 请求连接到本次校验通过的 IP，同时保留原始 Host 与 TLS SNI。

    HTTP 客户端看到的是固定 IP，因此不会在校验后再次解析受攻击者控制的域名；
    每个重定向都会形成新的请求并重新经过这里。按原始 authority 隔离底层连接池，
    避免共享同一 IP 的不同域名复用错误的 TLS 连接。
    """

    def __init__(self) -> None:
        self._transports: dict[tuple[str, bytes, int | None], Any] = {}

    def _transport_for(self, url):
        key = (url.scheme, url.raw_host, url.port)
        transport = self._transports.get(key)
        if transport is None:
            # 显式 transport 会让 AsyncClient 不创建环境代理 mounts，避免代理重新解析域名；
            # transport 自身仍保留 SSL_CERT_FILE（Android 用它指定可读取的 CA 证书束）。
            transport = httpx.AsyncHTTPTransport()
            self._transports[key] = transport
        return transport

    async def handle_async_request(self, request):
        from app.tools._http import UnsafeUrlError, resolve_public_url

        original_url = request.url
        original_extensions = request.extensions
        try:
            addresses = await asyncio.to_thread(resolve_public_url, str(original_url))
        except UnsafeUrlError as e:
            # 统一为 HTTP 客户端连接错误，让 SDK 保持既有的 LLMUnavailable 错误契约。
            raise httpx.ConnectError("拒绝连接非公网供应商地址", request=request) from e

        transport = self._transport_for(original_url)
        last_error = None
        request.extensions = dict(original_extensions)
        request.extensions["sni_hostname"] = original_url.raw_host.decode("ascii")
        try:
            # 保留 getaddrinfo 顺序并在连接失败时尝试下一个已验证地址，兼容双栈供应商。
            for address in addresses:
                request.url = original_url.copy_with(host=address)
                try:
                    return await transport.handle_async_request(request)
                except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                    last_error = e
            assert last_error is not None
            raise last_error
        finally:
            # Client 用原始 URL 处理相对重定向、日志与响应 request，不暴露固定 IP。
            request.url = original_url
            request.extensions = original_extensions

    async def aclose(self) -> None:
        for transport in self._transports.values():
            await transport.aclose()
        self._transports.clear()


def get_client(provider: Provider | None = None, *, require_model: bool = True) -> AsyncOpenAI:
    """构造 AsyncOpenAI 实例（按供应商配置）。

    require_model=False 用于"拉模型清单"这类场景：那时用户**还没选模型**
    （正是要靠这次调用去列出可选模型），若仍要求 ready 就会陷入鸡生蛋
    —— 实测过：探测硅基流动直接报"未指定模型名"。

    注意 `timeout`：推理模型首 token 可能很慢，默认 60s 见 LLM_TIMEOUT_S。
    """
    settings = get_settings()
    p = provider or current_provider()
    # 请求体带来的 base_url 是用户可控的出站目标 → 复用与 /api/providers/test 同一套 SSRF 守卫。
    # 放在这里而非各路由，是为了让**所有**出站 LLM 请求都必然经过它（含 /api/chat 那条路径）。
    try:
        from app.llm.providers import guard_request_base_url

        if not _VALIDATED_FACTORY.get():
            guard_request_base_url(p, settings)
    except ValueError as e:
        raise LLMUnavailable(str(e)) from e

    if p.needs_key and not p.api_key:
        raise LLMUnavailable(
            f"供应商「{p.label}」未配置 API Key：请在设置页填写，或改用 LLM_API_KEY / "
            "LLM_PROVIDERS 配置（OpenAI 兼容接口）。"
        )
    if require_model and not p.model:
        raise LLMUnavailable(
            f"供应商「{p.label}」未指定模型名：请填写或选择 model"
            "（如 deepseek-flash / glm-5.3 / qwen-plus）。"
        )
    # 超时按供应商取：本机推理天生慢一个量级且慢在 prefill 上 ——
    # 实测设备端 6096 token 提示词 prefill 就要 156s，用云端的 60s 全局默认必然超时，
    # 且现象是"降级到规则排版"，完全看不出是超时。详见 Provider.timeout_s。
    kwargs: dict[str, Any] = {
        "api_key": p.sdk_api_key,
        "base_url": p.base_url,
        "timeout": p.timeout_s or settings.llm_timeout_s,
    }
    if p.extra_headers:
        kwargs["default_headers"] = p.extra_headers
    client_options: dict[str, Any] = {}
    if p.source == "request" and not settings.llm_allow_private_base_url:
        # Preflight validation gives callers an early 400; transport pinning closes the later
        # DNS TOCTOU and revalidates every redirect and physical SDK retry.
        client_options["transport"] = _PublicEndpointTransport()
        client_options["follow_redirects"] = True
        client_options["trust_env"] = False
    if _VALIDATED_FACTORY.get():
        # Hooks observe every physical SDK retry, rather than just our ladder.
        client_options["event_hooks"] = {
            "request": [_on_http_request], "response": [_on_http_response]
        }
    if client_options:
        kwargs["http_client"] = DefaultAsyncHttpxClient(**client_options)
    return AsyncOpenAI(**kwargs)


_ORIGINAL_GET_CLIENT = get_client
_VALIDATED_FACTORY: contextvars.ContextVar[bool] = contextvars.ContextVar("llm_validated_factory", default=False)


@dataclass
class _Call:
    started: float = field(default_factory=time.perf_counter)
    provider: Provider | None = None
    lease: Any = None
    pool: Any = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_cache: tuple[int, int, int] | None = None
    first_content: bool = False
    first_text: bool = False
    # SDK sends sequential retry attempts; references are local to this call.
    pending_http: dict[int, float] = field(default_factory=dict)


_CALL: contextvars.ContextVar[_Call | None] = contextvars.ContextVar("llm_call", default=None)


async def _on_http_request(request) -> None:
    call = _CALL.get()
    if call is not None:
        # A retry means the previous transport attempt failed without headers.
        _finish_pending_http(call)
        call.pending_http[id(request)] = time.perf_counter()


async def _on_http_response(response) -> None:
    call = _CALL.get()
    if call is not None:
        started = call.pending_http.pop(id(response.request), None)
        if started is not None:
            try:
                from app.metrics import record_operation
                record_operation("llm.http_attempt", (time.perf_counter() - started) * 1000,
                                 response.status_code < 400)
            except Exception:
                _log.debug("记录 HTTP 指标失败")


def _finish_pending_http(call: _Call) -> None:
    try:
        from app.metrics import record_operation
        for started in call.pending_http.values():
            record_operation("llm.http_attempt", (time.perf_counter() - started) * 1000, False)
    except Exception:
        _log.debug("记录 HTTP 指标失败")
    finally:
        call.pending_http.clear()


async def _get_async_client(provider: Provider, *, require_model: bool = True):
    call = _CALL.get()
    if call is not None:
        call.provider = provider
    # Compatibility with callers/tests replacing get_client and with LM.
    if get_client is not _ORIGINAL_GET_CLIENT or os.environ.get("APP_VARIANT", "main").lower() == "lm":
        return get_client(provider) if require_model else get_client(provider, require_model=False)
    from app.llm.providers import guard_request_base_url
    settings = get_settings()
    try:
        # Keep validation per request (DNS is not cached), off the event loop.
        await asyncio.to_thread(guard_request_base_url, provider, settings)
    except ValueError as e:
        raise LLMUnavailable(str(e)) from e
    if call is None:
        raise RuntimeError("LLM client acquisition needs a call scope")
    from app.llm.pool import current_pool
    # Hash the COMPLETE provider and request configuration; don't store secret
    # keys in cache identifiers, metrics or diagnostics.
    identity = {"provider": asdict(provider), "timeout": settings.llm_timeout_s,
                "request": _ACTIVE_PROVIDER.get() or {},
                "max_tokens": settings.llm_max_tokens,
                "context_tokens": settings.llm_context_tokens}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()
    def factory():
        token = _VALIDATED_FACTORY.set(True)
        try:
            return get_client(provider) if require_model else get_client(provider, require_model=False)
        finally:
            _VALIDATED_FACTORY.reset(token)
    # Check model readiness even if a models-only client was already cached.
    if require_model and not provider.model:
        factory()  # validation raises before creating a client
    call.pool = current_pool()
    call.lease = await call.pool.acquire(key, factory)
    return call.lease.client


def _first_content(kind: str, text: str) -> None:
    call = _CALL.get()
    if call is None or not text:
        return
    try:
        from app.metrics import record_stage
        elapsed = (time.perf_counter() - call.started) * 1000
        if not call.first_content:
            call.first_content = True
            record_stage("llm.first_content", elapsed)
        if kind == "text" and not call.first_text:
            call.first_text = True
            record_stage("llm.first_text", elapsed)
    except Exception:
        _log.debug("记录首内容指标失败")


async def _finish_call(call: _Call, failed: bool, cancelled: bool) -> None:
    elapsed = (time.perf_counter() - call.started) * 1000
    _metrics_ref()["latency_ms"] += elapsed
    try:
        from app.metrics import record_llm
        _finish_pending_http(call)
        record_llm(call.provider.id if call.provider else "unknown", elapsed,
                   call.prompt_tokens, call.completion_tokens, failed=failed, cancelled=cancelled,
                   **({'prompt_cache':call.prompt_cache} if call.prompt_cache is not None else {}))
    except Exception:
        _log.debug("记录 LLM 指标失败")
    finally:
        if call.lease is not None:
            release = asyncio.create_task(call.pool.release(call.lease))
            try:
                await asyncio.shield(release)
            except asyncio.CancelledError:
                await release
                raise


def _managed(function):
    """One outcome/latency per logical call, including retries and cancellation."""
    if inspect.isasyncgenfunction(function):
        @functools.wraps(function)
        async def streaming(*args, **kwargs):
            if get_settings().llm_mock or os.environ.get("APP_VARIANT", "main").lower() == "lm":
                inner = function(*args, **kwargs)
                try:
                    async for item in inner:
                        yield item
                finally:
                    await inner.aclose()
                return
            call = _Call()
            failed = cancelled = False
            inner = function(*args, **kwargs)
            try:
                while True:
                    # Never leave our ContextVar installed across a yield;
                    # consumers can resume/close from a different asyncio task.
                    token = _CALL.set(call)
                    try:
                        kind, text = await inner.__anext__()
                        _first_content(kind, text)
                    except StopAsyncIteration:
                        break
                    finally:
                        _CALL.reset(token)
                    yield kind, text
            except (asyncio.CancelledError, GeneratorExit):
                cancelled = True
                raise
            except Exception:
                failed = True
                raise
            finally:
                token = _CALL.set(call)
                try:
                    try:
                        await inner.aclose()
                    finally:
                        await _finish_call(call, failed, cancelled)
                finally:
                    _CALL.reset(token)
        return streaming
    @functools.wraps(function)
    async def ordinary(*args, **kwargs):
        if get_settings().llm_mock or os.environ.get("APP_VARIANT", "main").lower() == "lm":
            return await function(*args, **kwargs)
        call = _Call()
        token = _CALL.set(call)
        failed = cancelled = False
        try:
            result = await function(*args, **kwargs)
            # Settings probes report their errors as values, preserving contract.
            failed = isinstance(result, dict) and result.get("ok") is False
            return result
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception:
            failed = True
            raise
        finally:
            try:
                await _finish_call(call, failed, cancelled)
            finally:
                _CALL.reset(token)
    return ordinary


# ---------------------------------------------------------------- 消息与响应
def _chat_finish_reason(resp_or_chunk) -> str:
    """取 chat completions 的 finish_reason（非流式响应或流式 chunk 都适用）。"""
    choices = getattr(resp_or_chunk, "choices", None) or []
    if not choices:
        return ""
    return getattr(choices[0], "finish_reason", "") or ""


def _responses_incomplete(resp) -> bool:
    """Responses 方言：status=incomplete 且原因与输出上限有关。"""
    status = getattr(resp, "status", "") or ""
    if status != "incomplete":
        return False
    details = getattr(resp, "incomplete_details", None)
    reason = getattr(details, "reason", "") if details is not None else ""
    # 没有 details 时也按截断处理：status=incomplete 本身就说明输出不完整
    return (not reason) or ("token" in reason) or ("length" in reason)


def _reasoning_of(message) -> str:
    """从响应 message 中提取思考内容（兼容 DeepSeek/OpenAI 两种字段）。"""
    for attr in ("reasoning_content", "reasoning"):
        v = getattr(message, attr, None)
        if v:
            return v or ""
    # 只有**前两个字段都为空**时才会走到这里 —— 也就是"这次没思考"的正常情况。
    # 所以必须对任何 SDK 版本都安全：`message.model_extra` 不是所有 openai SDK 版本都有
    # （本仓库锁的版本就没有），直接访问会在**关掉思考时 100% 抛 AttributeError**。
    # 这个 bug 之所以潜伏至今：云端默认开思考，`reasoning_content` 非空就提前 return 了，
    # 这段兜底从来没被执行到。直到本地推理把"关思考"变成必经之路才暴露出来。
    extra = getattr(message, "model_extra", None) or {}
    return extra.get("reasoning_content") or extra.get("reasoning") or ""


def build_messages(
    prompt: str,
    system: str | None = _SYSTEM_ASSISTANT,
    history: list[dict] | None = None,
) -> list[dict]:
    """组装 OpenAI 兼容的 messages 数组。

    结构：[system?] + history... + user(prompt)
    history 元素形如 {"role": "user"|"assistant", "content": "..."}，
    由调用方（编排层）负责裁剪长度，避免超出上下文窗口。
    """
    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    for h in history or []:
        role = h.get("role")
        content = h.get("content")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": prompt})
    return messages


def _split_system(messages: list[dict]) -> tuple[str | None, list[dict]]:
    """拆出 system 与其余消息。

    Responses API 的 `input` **不接受 system 角色**（系统提示走顶层 `instructions`），
    直接把 messages 原样塞进去会被 400 拒绝。
    """
    system = None
    rest: list[dict] = []
    for m in messages:
        if m.get("role") == "system" and system is None:
            system = m.get("content") or None
        else:
            rest.append(m)
    return system, rest


def _usage_tuple(usage, dialect: str) -> tuple[int, int, int]:
    """把两种方言的 usage 统一成 (prompt, completion, total)。

    Chat Completions: prompt_tokens / completion_tokens / total_tokens
    Responses:        input_tokens  / output_tokens     / total_tokens
    """
    if usage is None:
        return (0, 0, 0)
    if dialect == "responses":
        p = getattr(usage, "input_tokens", None)
        c = getattr(usage, "output_tokens", None)
    else:
        p = getattr(usage, "prompt_tokens", None)
        c = getattr(usage, "completion_tokens", None)
    total = getattr(usage, "total_tokens", None)
    p, c = int(p or 0), int(c or 0)
    total = int(total or 0) or (p + c)
    return (p, c, total)


def _prompt_cache_usage(usage, dialect: str) -> tuple[int, int, int] | None:
    """Reported hit/miss/input tokens; missing or contradictory metadata is unknown."""
    def get(obj, key):
        return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)

    prompt = get(usage, 'input_tokens' if dialect == 'responses' else 'prompt_tokens')
    details = get(usage, 'input_tokens_details' if dialect == 'responses' else 'prompt_tokens_details')
    direct = get(usage, 'prompt_cache_hit_tokens')
    nested = get(details, 'cached_tokens')
    hit = direct if direct is not None else nested
    if type(prompt) is not int or type(hit) is not int or not 0 <= hit <= prompt:
        return None
    if direct is not None and nested is not None and direct != nested:
        return None
    miss = get(usage, 'prompt_cache_miss_tokens')
    if miss is None:
        miss = prompt - hit
    if type(miss) is not int or miss < 0 or hit + miss != prompt:
        return None
    return hit, miss, prompt


def _record_usage(resp, latency_ms: float, dialect: str) -> None:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return
    p, c, t = _usage_tuple(usage, dialect)
    if not (p or c or t):
        return
    r = _metrics_ref()
    r["prompt_tokens"] += p
    r["completion_tokens"] += c
    r["total_tokens"] += t
    call = _CALL.get()
    cache = _prompt_cache_usage(usage,dialect)
    if call is not None:
        call.prompt_tokens += p
        call.completion_tokens += c
        call.prompt_cache = cache
        return
    r["latency_ms"] += latency_ms
    try:
        from app.metrics import record_llm

        record_llm(current_provider().id, latency_ms, p, c,
                   **({'prompt_cache':cache} if cache is not None else {}))
    except Exception:  # metrics must never affect model requests
        _log.debug("记录 LLM 指标失败", exc_info=True)


def _record_llm_failure(provider: Provider, started: float) -> None:
    if _CALL.get() is not None:
        return
    try:
        from app.metrics import record_llm_failure

        record_llm_failure(provider.id, (time.perf_counter() - started) * 1000.0)
    except Exception:  # metrics must never affect model requests
        _log.debug("记录 LLM 失败指标失败", exc_info=True)


def _reasoning_of_response(resp) -> str:
    """从 Responses API 的 Response 里抽推理摘要（结构比 chat 深一层）。"""
    chunks: list[str] = []
    for item in getattr(resp, "output", None) or []:
        if getattr(item, "type", None) != "reasoning":
            continue
        for s in getattr(item, "summary", None) or []:
            text = getattr(s, "text", None)
            if text:
                chunks.append(text)
    return "\n".join(chunks)


def _text_of_response(resp) -> str:
    """取 Responses 的正文；SDK 无 output_text 属性时手工聚合。"""
    text = getattr(resp, "output_text", None)
    if text:
        return text
    chunks: list[str] = []
    for item in getattr(resp, "output", None) or []:
        if getattr(item, "type", None) != "message":
            continue
        for c in getattr(item, "content", None) or []:
            if getattr(c, "type", None) == "output_text" and getattr(c, "text", None):
                chunks.append(c.text)
    return "".join(chunks)


# ---------------------------------------------------------------- 输出预算
def estimate_tokens(text: str) -> int:
    """按字符数粗略估算 token（中文约 1 token ≈ 1.5 字）。

    只用于"输出预算"和超窗告警 —— 精确计数需要 tokenizer（额外依赖/调用），
    而这里要回答的问题只是"还剩下多少额度可以写答案"，粗略足够。
    """
    settings = get_settings()
    per = settings.llm_chars_per_token or 1.5
    return int(len(text or "") / per) + 1


def _spec_override(key: str):  # noqa: ANN201
    """取请求级供应商描述里的覆盖项（如 max_tokens / context_tokens）。"""
    spec = _ACTIVE_PROVIDER.get() or {}
    return spec.get(key)


def effective_max_tokens(messages: list[dict], requested: int | None = None) -> int:
    """把输出上限收敛到"模型窗口装得下"的范围内。

    为什么需要：用户自备的模型窗口差别极大（8k / 32k / 128k）。若输出上限
    按固定值给，小窗口模型会直接 400（context_length_exceeded），
    而大窗口模型又写不满。这里按"窗口 - 已用输入 - 余量"动态收窄。
    """
    settings = get_settings()
    # 优先级：调用方显式传入 > 请求级覆盖（用户在自己那台设备上按模型窗口设置）> 服务端配置
    want = requested if requested is not None else (_spec_override("max_tokens") or settings.llm_max_tokens)
    window = _spec_override("context_tokens") or (settings.llm_context_tokens or 0)
    if window <= 0:
        return want
    used = sum(estimate_tokens(m.get("content", "")) for m in messages)
    # 余量给 512：不同实现把 system/工具定义/特殊 token 也算进窗口，留点空间更稳
    room = window - used - 512
    if room <= 0:
        _log.warning(
            "提示词已占满上下文窗口（估算 输入≈%d + 余量512 > 窗口 %d）——"
            "回答可能立即被截断，请调大 LLM_CONTEXT_TOKENS 或减少历史/事实注入",
            used, window,
        )
        # Exhausted context must never enlarge the caller's output budget.
        # Keep the existing zero sentinel (omit the output-limit parameter).
        return min(want, 256)
    if room < want:
        _log.info("按上下文窗口收窄输出上限：%d → %d（估算输入 %d / 窗口 %d）",
                  want, room, used, window)
        return room
    return want


# ---------------------------------------------------------------- 请求参数
def _stream_usage_enabled() -> bool:
    """流式请求要不要带 `stream_options.include_usage`。

    读配置失败（例如在极简的测试环境里 settings 尚不可用）时**返回 True**：
    少了它界面上的 token 计数就永远是 0，而这正是本函数存在的理由 ——
    宁可多发一个上游可能不认的参数（有降级阶梯兜底），也不要静默地不报用量。
    """
    try:
        return bool(get_settings().llm_stream_usage)
    except Exception:  # noqa: BLE001
        return True


def _kwargs_for(
    dialect: str,
    provider: Provider,
    *,
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int | None,
    json_mode: bool,
    no_think: bool,
    dropped: set[str],
    json_schema: dict | None = None,
    json_schema_name: str = "result",
    stream: bool = False,
) -> dict[str, Any]:
    """按方言组装请求参数；`dropped` 里的键不出现（参数降级阶梯的结果）。"""
    extra_body = dict(provider.extra_body)
    # 关思考的字段**按供应商**下发：各家字段名不同，而且不认时是**静默忽略**
    # （表现为"关不掉、思考 token 吃满预算、正文为空"）。见 Provider.no_think_body。
    no_think_field = "enable_thinking"
    # 供应商级的强制关思考优先于调用方：见 Provider.always_no_think
    # （运行期装上的设备端模型拿不到全局配置，只能靠这条）
    no_think = bool(no_think or provider.always_no_think)
    if not no_think and _spec_override("thinking_enabled") is True and "enable_thinking" not in dropped:
        if dialect == "responses":
            extra_body["reasoning"] = {"effort": "medium", "summary": "auto"}
            no_think_field = "reasoning"
        elif provider.id == "deepseek":
            extra_body["thinking"] = {"type": "enabled"}
            no_think_field = "thinking"
        else:
            extra_body["enable_thinking"] = True
    if no_think and "enable_thinking" not in dropped:
        no_think_body = provider.no_think_body or {"enable_thinking": False}
        no_think_field = next(iter(no_think_body), "enable_thinking")
        extra_body.update(no_think_body)
    if "enable_thinking" in dropped:
        extra_body.pop(no_think_field, None)
        extra_body.pop("enable_thinking", None)
    if "extra_body" in dropped:
        extra_body = {}

    kw: dict[str, Any] = {"model": model}
    if dialect == "chat_completions":
        kw["messages"] = messages
        if temperature is not None and "temperature" not in dropped:
            kw["temperature"] = temperature
        if max_tokens and "max_tokens" not in dropped:
            kw["max_tokens"] = max_tokens
        if json_mode and "response_format" not in dropped:
            if json_schema:
                kw["response_format"] = {
                    "type": "json_schema",
                    # 不传 strict：strict 要求 additionalProperties:false 且所有字段必填，
                    # 而本项目的 schema 用 draft-07 的 ["string","null"] 写法（更宽松、
                    # 本地服务全都吃）。省略 strict 两端兼容性最好，约束效果不变。
                    "json_schema": {"name": json_schema_name, "schema": json_schema},
                }
            else:
                kw["response_format"] = {"type": "json_object"}
        # 流式请求要**显式索取 usage**：OpenAI 兼容规范下流式响应的 usage 默认不下发
        # （末块只有一个空的 choices），不传这个参数就永远是 0 —— 实测界面上
        # 「本次 token used: 0（输入 0 / 输出 0）」正是这个原因，**不是"模型没算"**。
        # 上游不认时由 `_DROPPABLE_PARAMS` 的降级阶梯丢掉重试；阶梯认不出来时
        # 可用 LLM_STREAM_USAGE=false 关掉（见 config.llm_stream_usage）。
        if stream and "stream_options" not in dropped and _stream_usage_enabled():
            kw["stream_options"] = {"include_usage": True}
    else:
        system, rest = _split_system(messages)
        if system:
            kw["instructions"] = system
        # Chat and Responses name multimodal content blocks differently. Keep
        # plain strings byte-for-byte unchanged for existing text-only callers.
        rest = [dict(m, content=[
            {"type": "input_text", "text": block["text"]}
            if block.get("type") == "text" else
            {"type": "input_image", "image_url": block["image_url"]["url"]}
            if block.get("type") == "image_url" else block
            for block in m["content"]
        ]) if isinstance(m.get("content"), list) else m for m in rest]
        kw["input"] = rest
        if temperature is not None and "temperature" not in dropped:
            kw["temperature"] = temperature
        if max_tokens and "max_tokens" not in dropped:
            kw["max_output_tokens"] = max_tokens
        if json_mode and "response_format" not in dropped:
            if json_schema:
                kw["text"] = {"format": {
                    "type": "json_schema", "name": json_schema_name,
                    "schema": json_schema,
                }}
            else:
                kw["text"] = {"format": {"type": "json_object"}}
    if extra_body:
        kw["extra_body"] = extra_body
    if provider.extra_headers:
        kw["extra_headers"] = provider.extra_headers
    return kw


def _dialect_key(provider: Provider) -> str:
    if os.environ.get("APP_VARIANT", "main").lower() == "lm":
        return provider.cache_key()
    return hashlib.sha256(json.dumps(asdict(provider), sort_keys=True, default=str).encode()).hexdigest()


def _initial_dialect(provider: Provider) -> str:
    if provider.api != "auto":
        return provider.api
    return _DIALECT_CACHE.get(_dialect_key(provider), "chat_completions")


def _alternate(dialect: str) -> str:
    return "responses" if dialect == "chat_completions" else "chat_completions"


class _Ladder:
    """参数降级阶梯的状态机（非流式与流式共用同一套判定）。"""

    def __init__(self, provider: Provider):
        self.provider = provider
        self.dialect = _initial_dialect(provider)
        self.dropped: set[str] = set()
        self.attempts = 0

    @property
    def exhausted(self) -> bool:
        return self.attempts >= _MAX_ATTEMPTS

    def advance(self, e: Exception) -> str | None:
        """根据失败原因决定下一步：返回新方言 / 空串表示"丢参数后重试" / None 表示放弃。"""
        if self.exhausted:
            return None
        # 1) auto 模式下的方言切换（只切一次，且只在端点确实不存在时）
        if (
            self.provider.api == "auto"
            and "dialect" not in self.dropped
            and _is_endpoint_missing(e)
        ):
            self.dropped.add("dialect")
            self.dialect = _alternate(self.dialect)
            _DIALECT_CACHE[_dialect_key(self.provider)] = self.dialect
            if os.environ.get("APP_VARIANT", "main").lower() != "lm":
                while len(_DIALECT_CACHE) > 128:
                    _DIALECT_CACHE.pop(next(iter(_DIALECT_CACHE)))
            _log.info(
                "供应商 %s 的 chat_completions 端点不存在，改用 %s 方言并缓存",
                self.provider.id, self.dialect,
            )
            return ""
        # 2) 可选参数不被支持 → 丢掉它重试
        param = _unsupported_param(e)
        if param and param not in self.dropped:
            self.dropped.add(param)
            _log.info("供应商 %s 不支持参数 %s，已丢弃后重试", self.provider.id, param)
            return ""
        return None


async def _create_once(client: AsyncOpenAI, ladder: _Ladder, kw: dict[str, Any]):
    """发一次非流式请求。"""
    if ladder.dialect == "chat_completions":
        return await client.chat.completions.create(**kw)
    return await client.responses.create(**kw)


async def _create_stream(client: AsyncOpenAI, ladder: _Ladder, kw: dict[str, Any]):
    """开一次流式请求（返回上游流对象）。"""
    if ladder.dialect == "chat_completions":
        return await client.chat.completions.create(stream=True, **kw)
    return await client.responses.create(stream=True, **kw)


def _map_chat_chunk(chunk) -> list[tuple[str, str]]:
    """Chat Completions 的一个 chunk → [(kind, text)]。"""
    out: list[tuple[str, str]] = []
    choices = getattr(chunk, "choices", None) or []
    if not choices:
        return out
    delta = choices[0].delta
    rt = getattr(delta, "reasoning_content", None)
    if rt:
        out.append(("think", rt))
    ct = getattr(delta, "content", None)
    if ct:
        out.append(("text", ct))
    return out


def _map_responses_event(ev) -> tuple[list[tuple[str, str]], str | None]:
    """Responses 的一个流事件 → ([(kind, text)], 新方言提示或 None)。

    事件类型（实测 openai SDK 3.x）：
      response.output_text.delta               → 正文增量（.delta）
      response.reasoning_summary_text.delta    → 推理摘要增量（.delta）
      response.reasoning_text.delta            → 部分实现用这个名
      response.completed                       → 收尾（usage 在 .response.usage）
      response.failed / response.error         → 失败
    """
    etype = getattr(ev, "type", "") or ""
    delta = getattr(ev, "delta", None)
    if etype == "response.output_text.delta" and delta:
        return [("text", delta)], None
    if etype in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta") and delta:
        return [("think", delta)], None
    if etype in ("response.failed", "response.error"):
        err = getattr(ev, "error", None) or getattr(getattr(ev, "response", None), "error", None)
        msg = getattr(err, "message", None) or str(err or "上游返回失败事件")
        raise LLMUnavailable("LLM 上游返回失败事件；请检查供应商服务状态。")
    return [], None


def _stream_usage(chunk, dialect: str):
    """从流式 chunk/事件上取 usage（两种方言位置不同）。"""
    if dialect == "responses":
        if (getattr(chunk, "type", "") or "") == "response.completed":
            return getattr(getattr(chunk, "response", None), "usage", None)
        return None
    return getattr(chunk, "usage", None)


async def _aclose_stream(stream: Any) -> None:
    """尽力关闭上游流对象（兼容 aclose/close 两种形态）。"""
    aclose = getattr(stream, "aclose", None)
    if aclose is not None:
        try:
            await aclose()
        except (GeneratorExit, RuntimeError) as e:
            _log.debug("关闭上游流时忽略：%s", type(e).__name__)
        except Exception:  # noqa: BLE001
            _log.debug("关闭上游流失败", exc_info=True)
        return
    close = getattr(stream, "close", None)
    if close is not None:
        try:
            result = close()
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001
            _log.debug("关闭上游流失败")


# ---------------------------------------------------------------- 对外 API
def _gen_no_think(no_think: bool | None) -> bool:
    """生成阶段要不要关思考：显式传参优先，否则读配置（默认 False = 云端行为不变）。

    **本地小模型必须打开**（`LLM_GENERATION_NO_THINK=true`）。实测（llama-server +
    Qwen3.5-0.8B、max_tokens=64、问"G1 始发站"）：

        什么关闭参数都不传      → 正文 0 字、思考 202 字、finish_reason=length
        reasoning_effort=none  → 正文 15 字、思考 0 字、finish_reason=stop   ← 唯一有效
        enable_thinking=false  → 正文 0 字、思考 216 字、finish_reason=length（**被静默忽略**）

    也就是说：本地生成若不关思考，**思考会把输出预算吃光、正文一个字都没有** ——
    不是"慢一点"，是整条生成链路不可用。而生成路径原先硬编码 `no_think=False`
    （早期只考虑了云端，云端多烧几百思考 token 只是贵一点），所以本地推理一接上就全废。
    关思考的字段名按供应商走，见 `_kwargs_for` 与 `Provider.no_think_body`。
    """
    if no_think is not None:
        return no_think
    requested = _spec_override("thinking_enabled")
    if isinstance(requested, bool):
        return not requested
    return bool(getattr(get_settings(), "llm_generation_no_think", False))


@_managed
async def chat_with_reasoning(
    prompt: str,
    *,
    system: str | None = _SYSTEM_ASSISTANT,
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int | None = None,
    history: list[dict] | None = None,
    no_think: bool | None = None,
) -> tuple[str, str]:
    """普通文本生成，返回 (回答, 思考内容 think)。

    think 取自模型的推理字段（reasoning_content/reasoning 或 Responses 的推理摘要），
    在 Mock 模式下返回占位思考。若模型不返回推理字段，则 thinking 为空串。
    history 为多轮上下文（不含本次 prompt）。
    """
    settings = get_settings()
    if settings.llm_mock:
        from app.llm import _mock

        return (await _mock.mock_chat(prompt, history=history), "(Mock 思考：解析 prompt 结构（问题/槽位/事实）后按固定模板排版。)")

    provider = current_provider()
    client = await _get_async_client(provider)
    messages = build_messages(prompt, system, history)
    max_tokens = effective_max_tokens(messages, max_tokens)
    ladder = _Ladder(provider)

    while True:
        ladder.attempts += 1
        kw = _kwargs_for(
            ladder.dialect, provider, messages=messages, model=model or provider.model,
            temperature=temperature, max_tokens=max_tokens, json_mode=False,
            no_think=_gen_no_think(no_think), dropped=ladder.dropped,
        )
        _t0 = time.perf_counter()
        try:
            resp = await _create_once(client, ladder, kw)
        except Exception as e:  # noqa: BLE001 —— 向上抛统一异常以便编排层降级
            decision = ladder.advance(e)
            if decision is not None:
                continue
            _record_llm_failure(provider, _t0)
            raise LLMUnavailable(_err_diagnostic(e, provider=provider, dialect=ladder.dialect)) from e

        _record_usage(resp, (time.perf_counter() - _t0) * 1000.0, ladder.dialect)
        if ladder.dialect == "chat_completions":
            if _chat_finish_reason(resp) == "length":
                mark_truncated()
            msg = resp.choices[0].message
            return (msg.content or "", _reasoning_of(msg))
        if _responses_incomplete(resp):
            mark_truncated()
        return (_text_of_response(resp), _reasoning_of_response(resp))


@_managed
async def stream_completion(
    prompt: str,
    *,
    system: str | None = _SYSTEM_ASSISTANT,
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int | None = None,
    history: list[dict] | None = None,
    no_think: bool | None = None,
) -> AsyncIterator[tuple[str, str]]:
    """流式生成，逐块产出 (kind, text)。

    kind ∈ {"think", "text"}：reasoning 模型先流 think，再流 text（回答）。
    Mock 模式下产出占位 think 与若干 text 分块，保证整链可用。
    流式调用结束后，若响应带 usage 则记入运行级计费。
    history 为多轮上下文（不含本次 prompt）。
    """
    settings = get_settings()
    if settings.llm_mock:
        from app.llm import _mock

        yield ("think", "(Mock 思考：确定性规则流程——解析 prompt 结构后按模板排版，不做推理。)")
        for piece in await _mock.mock_stream_chunks(prompt, history=history):
            yield ("text", piece)
        return

    provider = current_provider()
    client = await _get_async_client(provider)
    messages = build_messages(prompt, system, history)
    max_tokens = effective_max_tokens(messages, max_tokens)
    ladder = _Ladder(provider)

    # 流式请求的失败常在**首个事件**才暴露（SDK 先返回流对象，连接错误延后抛出），
    # 因此打开流之后要先"预取一个事件"才能判断方言/参数是否需要降级。
    stream = None
    first = None
    request_started = time.perf_counter()
    while True:
        ladder.attempts += 1
        kw = _kwargs_for(
            ladder.dialect, provider, messages=messages, model=model or provider.model,
            temperature=temperature, max_tokens=max_tokens, json_mode=False,
            no_think=_gen_no_think(no_think), dropped=ladder.dropped,
            stream=True,          # 流式：显式索取 usage，否则界面上永远是 0
        )
        t0 = time.perf_counter()
        try:
            stream = await _create_stream(client, ladder, kw)
            it = stream.__aiter__()
            try:
                first = await it.__anext__()
            except StopAsyncIteration:
                first = None
            break
        except (asyncio.CancelledError, GeneratorExit):
            if stream is not None:
                await _aclose_stream(stream)
            raise
        except Exception as e:  # noqa: BLE001
            if stream is not None:
                await _aclose_stream(stream)
                stream = None
            decision = ladder.advance(e)
            if decision is not None:
                continue
            _record_llm_failure(provider, t0)
            raise LLMUnavailable(_err_diagnostic(e, provider=provider, dialect=ladder.dialect)) from e

    # 流式 usage 是"到当前为止的累计值"：逐 chunk 直接累加会重复膨胀，
    # 因此按增量计入（当前累计 - 上次累计），延迟只计一次。
    prev = {"prompt": 0, "completion": 0, "total": 0}
    cache_prev = None
    _latency_recorded = False
    metrics = _metrics_ref()  # 当前上下文的计费 dict（惰性创建，勿用模块级共享对象）
    try:
        pending = first
        while True:
            if pending is None:
                try:
                    chunk = await it.__anext__()
                except StopAsyncIteration:
                    break
            else:
                chunk = pending
                pending = None

            usage = _stream_usage(chunk, ladder.dialect)
            if usage is not None:
                p, c, t = _usage_tuple(usage, ladder.dialect)
                observed_cache = _prompt_cache_usage(usage, ladder.dialect)
                # Cumulative usage is one observation per call, not per chunk.
                # Never keep an earlier cache numerator with a different input total.
                cache_prev = observed_cache
                if t or p or c:
                    metrics["prompt_tokens"] += max(p - prev["prompt"], 0)
                    metrics["completion_tokens"] += max(c - prev["completion"], 0)
                    metrics["total_tokens"] += max(t - prev["total"], 0)
                    prev.update(prompt=p, completion=c, total=t)
                    if not _latency_recorded and _CALL.get() is None:
                        metrics["latency_ms"] += (time.perf_counter() - t0) * 1000.0
                        _latency_recorded = True

            if ladder.dialect == "chat_completions":
                # 末个 chunk 会带 finish_reason；"length" 即触到长度上限
                if _chat_finish_reason(chunk) == "length":
                    mark_truncated()
                for item in _map_chat_chunk(chunk):
                    yield item
            else:
                if _responses_incomplete(getattr(chunk, "response", None)) or _responses_incomplete(chunk):
                    mark_truncated()
                for item in _map_responses_event(chunk)[0]:
                    yield item
    except Exception as e:
        if _CALL.get() is None:
            raise
        raise LLMUnavailable(_err_diagnostic(e, provider=provider, dialect=ladder.dialect)) from e
    finally:
        # **必须**显式关闭上游流：用户中途"停止"或下游异常时，
        # 生成器被 aclose/GeneratorExit 中断，若不关闭则 httpx 连接与 socket 会一直挂着
        # （openai/httpx 客户端均无 __del__ 兜底，只能等 GC 且时机不确定）。
        if stream is not None:
            await _aclose_stream(stream)
        try:
            from app.metrics import record_llm

            call = _CALL.get()
            if call is not None:
                call.prompt_tokens += prev["prompt"]
                call.completion_tokens += prev["completion"]
                call.prompt_cache = cache_prev
            else:
                record_llm(provider.id, (time.perf_counter() - request_started) * 1000.0,
                           prev["prompt"], prev["completion"],
                           **({'prompt_cache':cache_prev} if cache_prev is not None else {}))
        except Exception:  # metrics must never affect model requests
            _log.debug("记录流式 LLM 指标失败", exc_info=True)


async def chat(
    prompt: str,
    *,
    system: str | None = _SYSTEM_ASSISTANT,
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int | None = None,
    history: list[dict] | None = None,
) -> str:
    """普通文本生成，返回回答字符串（思考内容见 chat_with_reasoning）。"""
    content, _ = await chat_with_reasoning(
        prompt, system=system, model=model, temperature=temperature,
        max_tokens=max_tokens, history=history,
    )
    return content


@_managed
async def chat_structured(
    prompt: str,
    schema: dict,
    *,
    system: str | None = _SYSTEM_STRUCTURED,
    model: str | None = None,
    temperature: float = 0.0,
    history: list[dict] | None = None,
    no_think: bool | None = None,
    schema_in_prompt: bool = True,
    prompt_tail: str = "",
    images: list[dict[str, str]] | None = None,
    max_tokens: int | None = None,
) -> Any:
    """结构化输出：让模型严格按提供的 JSON Schema 输出。

    `no_think=True` 时会带上 `enable_thinking=False`（OpenAI 兼容的 `extra_body`）：
    分类/抽取这类任务里"思考 token"纯属延迟（实测槽位抽取的 reasoning tokens 达 243，
    关掉后 3.3s → 1.1s）。**不被支持时自动丢弃该参数重试**（见 `_Ladder`），
    避免"优化变成故障"。

    两种方言下的结构约束方式不同：Chat Completions 用 `response_format`，
    Responses 用 `text.format`；都由 `_kwargs_for` 处理。

    `schema_in_prompt=False` 时**不把 schema 原文拼进提示词** —— 调用方自己负责
    说清输出格式。这是给本地小模型准备的：把 JSON Schema 原文（尤其中文的字段描述）
    甩给 2B 模型，实测它会**把 schema 骨架当成答案模板照抄回来**
    （输出 `{"type":"object","properties":{"intent":"查询余票"}}`），而不是生成实例。
    改成"模板 + 一个算例"就正常了，而且提示词还短了近千 token。
    详见 docs/local-model.md 与 `planner._SLM_OUTPUT_TEMPLATE`。

    `prompt_tail` 是**随请求变化的那部分**（本次用户输入），会被拼在整个提示词的最后。
    为什么要有这个参数：本地推理（Ollama / llama-server）会复用上一次请求的**公共前缀**
    KV cache，把变量放中间等于让后面的 schema/指令全部作废、每次重算 prefill ——
    而本地推理的延迟几乎全在 prefill。固定顺序 = `prompt` → （schema）→ `prompt_tail`。

    用法：
        data = await chat_structured("……", schema={"$schema":"…", "type":"object", "properties":{...}})
    返回解析后的 dict（键名遵循 schema 的 properties）。
    history 为多轮上下文，用于消解指代（如"那明天呢"承接上一轮的车次）。
    images 为当前消息的图片（mime、content_base64），不写入历史或日志。
    明确不支持图片输入时抛 ImageInputUnsupported，供调用方本地 OCR 回退。
    """
    settings = get_settings()
    if settings.llm_mock:
        from app.llm import _mock

        return await _mock.mock_structured(prompt, schema)

    # 不传就沿用配置（默认关）。**必须在这里兜底**：以前只有合并调用显式传了 no_think，
    # 兜底的 intent.classify / extract.fill 走的是默认 False —— 于是"关思考"这条配置
    # 只管住了主路径，一退回兜底路径就又开始思考。云端只是白烧钱和时间，
    # 本地小模型则是灾难：思考 token 吃满预算、正文为空、客户端直接超时。
    if no_think is None:
        no_think = bool(getattr(settings, "llm_structured_no_think", True))

    provider = current_provider()
    client = await _get_async_client(provider)
    # A separately configured extraction/classification model may be text-only.
    # Image requests must use the user's conversation (vision) model instead.
    _model = model or (provider.model if images else provider.effective_structured_model)
    schema_json = json.dumps(schema, ensure_ascii=False)
    # 是否把**完整 schema** 下发给上游做约束解码（而不只是声明"要一个 JSON 对象"）。
    # 本地小模型必开：小模型"根本没输出 JSON"的比例高得离谱，而约束解码是唯一能把合法率
    # 拉到接近 100% 的手段；云端网关大多不支持，开了要多付一次失败往返（见 config 注释）。
    constrained = schema if getattr(settings, "llm_structured_json_schema", False) else None
    # 约定：结果必须是一个 JSON 对象，键名须取自 schema 的 properties。
    user_prompt = (
        f"{prompt}\n\n"
        "必须输出一个 JSON 对象，仅包含以下字段（若某字段用户未提及，取 null 或空串），"
        "不要输出任何额外文字或 markdown 代码块围栏：\n"
        f"{schema_json}"
    ) if schema_in_prompt else prompt
    # 变量部分**永远拼在最后**：这一条决定了本地推理能不能吃到前缀缓存（见 docstring）
    user_prompt += prompt_tail
    messages = build_messages(user_prompt, system, history)
    if images:
        blocks: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        for image in images:
            mime = image.get("mime")
            encoded = image.get("content_base64")
            if mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"} or not isinstance(encoded, str) or not encoded:
                raise ValueError("图片类型或内容无效")
            blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
        messages[-1] = {"role": "user", "content": blocks}
    ladder = _Ladder(provider)

    while True:
        ladder.attempts += 1
        kw = _kwargs_for(
            ladder.dialect, provider, messages=messages, model=_model,
            temperature=temperature, max_tokens=effective_max_tokens(messages, max_tokens) if max_tokens else 0, json_mode=True,
            no_think=no_think, dropped=ladder.dropped,
            json_schema=constrained, json_schema_name="railfan_structured",
        )
        _t0 = time.perf_counter()
        try:
            resp = await _create_once(client, ladder, kw)
        except Exception as e:  # noqa: BLE001
            if images and _image_input_unsupported(e):
                _record_llm_failure(provider, _t0)
                raise ImageInputUnsupported("当前模型不支持图片输入，请使用本地文字识别。") from e
            decision = ladder.advance(e)
            if decision is not None:
                continue
            _record_llm_failure(provider, _t0)
            raise LLMUnavailable(_err_diagnostic(e, provider=provider, dialect=ladder.dialect)) from e

        _record_usage(resp, (time.perf_counter() - _t0) * 1000.0, ladder.dialect)
        if ladder.dialect == "chat_completions":
            content = resp.choices[0].message.content or ""
        else:
            content = _text_of_response(resp)
        break

    obj = _parse_json_object(content)

    # 只保留 schema 声明过的键，避免噪声键混入
    props = set((schema.get("properties") or {}).keys())
    if props and isinstance(obj, dict):
        obj = {k: obj.get(k) for k in props}
    return obj


@_managed
async def list_models(provider: Provider | None = None) -> dict:
    """只拉取供应商的**可用模型清单**（不发起对话请求，因此不消耗 token）。

    为什么单独做（而不是复用 probe_provider）：设置页填完 Key 就要立刻给出模型下拉，
    此时应当**便宜且快**；probe 会真发一次对话请求，用它来填下拉框既慢又费钱。

    返回：{ok, models: [id...], truncated, error?}
    不少网关不实现 GET /models（或未开放），此时 ok=False 并给出可读原因 ——
    前端据此退回手工输入，而不是给一个空下拉框让人不知所措。
    """
    p = provider or current_provider()
    try:
        # 关键：此时可能还没有模型名（就是要靠这次调用列出来），故 require_model=False
        client = await _get_async_client(p, require_model=False)
    except LLMUnavailable as e:
        return {"ok": False, "models": [], "error": str(e)}

    try:
        resp = await client.models.list()
    except Exception as e:  # noqa: BLE001 —— 探测失败是预期路径，转成结构化结果
        return {
            "ok": False,
            "models": [],
            "error": _err_diagnostic(e, provider=p, dialect="models"),
            "note": "该供应商可能未实现 GET /models；可直接手工填写模型名",
        }

    ids = sorted({getattr(m, "id", None) for m in (getattr(resp, "data", None) or []) if getattr(m, "id", None)})
    chat_ids = [i for i in ids if _looks_like_chat_model(i)]
    _log.info("供应商 %s 返回 %d 个模型（其中疑似对话模型 %d 个）", p.id, len(ids), len(chat_ids))
    # 同时给出全量与"疑似对话"两份：网关的模型命名没有统一约定，靠 id 猜不可能百分百准，
    # 所以前端默认展示 chat_models，同时保留"显示全部"，避免把用户真正想用的模型藏起来。
    return {
        "ok": True,
        "models": ids[:500],
        "chat_models": chat_ids[:500],
        "truncated": len(ids) > 500,
    }


# 明确不是对话模型的典型命名（embedding / 重排 / 图像 / 语音 / 视频 / OCR / 审核）
_NON_CHAT_HINTS = (
    "embedding", "embed", "rerank", "bge-", "bge_", "m3e", "gte-",
    "ocr", "asr", "tts", "whisper", "speech", "voice", "audio", "cosyvoice", "sensevoice",
    "image", "kolors", "stable-diffusion", "sd-", "dall-e", "wan2", "i2v", "t2v", "video",
    "moderation", "guard", "sam", "clip", "paddleocr",
)


def _looks_like_chat_model(model_id: str) -> bool:
    """按命名启发式判断"像不像对话模型"。

    只用于**排序与默认展示**，不做硬过滤 —— 命名无统一标准，猜错时用户还能
    "显示全部"选到；反过来把用户的模型藏起来才是更糟的失败。
    """
    low = (model_id or "").lower()
    return not any(h in low for h in _NON_CHAT_HINTS)


def _strip_trailing_commas(text: str) -> str:
    """去掉 JSON 里的尾随逗号（`{"a":1,}` / `[1,2,]`）。

    小模型最常见的"几乎对了"的格式错误。这是一个**无损**变换：尾随逗号在 JSON 里
    本来就非法，删掉不改变任何语义，因此不需要"猜"。**只做这一种修复**——
    补引号、补括号、补截断字段都属于"编造值"，宁可让它失败（见下方说明）。
    """
    return re.sub(r",(\s*[}\]])", r"\1", text)


def _parse_json_object(content: str) -> dict:
    """把模型输出解析成 JSON 对象（容忍 markdown 围栏、前后噪声、尾随逗号）。

    社区版要面对几十家网关，"严格只输出 JSON"并不总能被遵守：
    实测常见 ` ```json ... ``` ` 围栏、句子前后带解释。宽松解析能省掉一整轮失败重试。

    结构化层只接受 JSON 对象：数组/字符串/数字/null 都会让下游 AttributeError 逃出
    LLMUnavailable 契约（曾经导致意图/抽取不再降级、整个请求报错）。

    **失败时抛 `LLMOutputInvalid`**（`LLMUnavailable` 的子类）：语义是"服务通、输出不能用"，
    调用方据此可以选择换条更简单的路再试，而不是直接放弃（见该类 docstring）。

    **刻意不做**的修复：输出被 max_tokens 截断时补全括号。补齐会让"没答完的值"变成
    一个看起来正常的错值（如截断的站名），这与本项目"宁可说不认识"的口径冲突。
    截断单独给一句可读的诊断，让人知道该调大输出预算。
    """
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1] if "\n" in text else text
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
        text = text.strip()

    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for cand in list(candidates):
        fixed = _strip_trailing_commas(cand)
        if fixed != cand:
            candidates.append(fixed)

    # 不能用 None 当"没解析出来"的哨兵：`null` 本身是合法 JSON，
    # "解析成功但值是 None"与"压根没解析成功"必须分开（这个坑被测试逮到过）。
    _MISSING = object()
    obj: Any = _MISSING
    last_err: Exception | None = None
    for cand in candidates:
        try:
            obj = json.loads(cand)
            break
        except json.JSONDecodeError as e:
            last_err = e

    if obj is _MISSING:
        # 截断（回一句话但 JSON 没闭合）与"压根没输出 JSON"是两种病，诊断分开
        if len(text) >= 40 and text.count("{") > text.count("}"):
            raise LLMOutputInvalid(
                "LLM 输出疑似被截断（JSON 括号未闭合，"
                "可能是 max_tokens 不够或被上游截流）"
            )
        raise LLMOutputInvalid(f"LLM 返回非 JSON（无法解析结构化输出）: {last_err}")

    if not isinstance(obj, dict):
        raise LLMOutputInvalid(
            f"LLM 返回的 JSON 不是对象（实际为 {type(obj).__name__}），无法用于结构化解析"
        )
    return obj


# ---------------------------------------------------------------- 连通性探测
@_managed
async def probe_provider(provider: Provider | None = None, *, with_models: bool = True) -> dict:
    """用一个**极小**的真实请求探测供应商是否可用（供「测试连接」按钮使用）。

    为什么不做成纯 HTTP 探活：能连通不等于能用 —— 用户真正会踩的是
    模型名错误、Key 无权、方言不对。这些都只有在真发一次请求时才会暴露。
    代价是一次 max_tokens=8 的调用（可忽略）。

    返回 dict（**绝不包含 Key 或上游原文**）：
        {ok, provider, base_url, dialect, model, latency_ms, error?, models?}
    """
    p = provider or current_provider()
    out: dict[str, Any] = {
        "ok": False,
        "provider": p.id,
        "label": p.label,
        "base_url": p.base_url,
        "api": p.api,
        "model": p.model,
        "key_required": p.needs_key,
    }
    try:
        client = await _get_async_client(p)
    except LLMUnavailable as e:
        out["error"] = str(e)
        return out

    ladder = _Ladder(p)
    messages = [{"role": "user", "content": "ping"}]
    while True:
        ladder.attempts += 1
        kw = _kwargs_for(
            ladder.dialect, p, messages=messages, model=p.model, temperature=0.0,
            max_tokens=8, json_mode=False, no_think=False, dropped=ladder.dropped,
        )
        t0 = time.perf_counter()
        try:
            resp = await _create_once(client, ladder, kw)
            if _CALL.get() is not None:
                _record_usage(resp, (time.perf_counter() - t0) * 1000, ladder.dialect)
        except Exception as e:  # noqa: BLE001 —— 探测失败是预期路径，转成结构化结果
            decision = ladder.advance(e)
            if decision is not None:
                continue
            out["error"] = _err_diagnostic(e, provider=p, dialect=ladder.dialect)
            out["dialect"] = ladder.dialect
            return out
        out["ok"] = True
        out["dialect"] = ladder.dialect
        out["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        break

    if with_models:
        # 尽力而为：不少网关实现了 GET /models，能顺手帮用户挑模型名；
        # 没实现也不影响"可用"这个结论。
        try:
            resp = await client.models.list()
            ids = [getattr(m, "id", None) for m in (getattr(resp, "data", None) or [])]
            out["models"] = sorted({i for i in ids if i})[:200]
        except Exception as e:  # noqa: BLE001
            _log.debug("列举模型失败（不影响可用性结论）：%s", type(e).__name__)
    return out
