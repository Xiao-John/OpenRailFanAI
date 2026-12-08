"""共享的数据模型：三层流水线的结果结构。

独立于此模块以避免 chat 路由与 orchestrator 之间的循环导入。
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, validator, constr, root_validator

from app.config import get_settings
from app.ui_context import UIContext


# ---- 多轮上下文 ----
class ChatMessage(BaseModel):
    """一条历史消息（用于多轮上下文）。"""

    role: Literal["user", "assistant"] = Field(..., description="消息角色")
    content: str = Field("", max_length=16000, description="消息文本内容")


# ---- 入参 ----
class ChatRequest(BaseModel):
    message: str = Field(
        ...,
        max_length=16000,
        description="用户输入的一句自然语言，如：吉林市XX区，要拍CR400AF，今天下午",
    )
    session_id: Optional[str] = Field(None, description="会话标识（前端生成，用于日志关联）")
    history: list[ChatMessage] = Field(
        default_factory=list,
        max_items=40,
        description="此前已完成的多轮对话（不含本次 message），用于上下文理解",
    )
    memory_mode: Literal["off", "local"] = "off"
    memory_source_id: Optional[constr(strict=True, min_length=1, max_length=128)] = None
    memory_exclude_ids: list[constr(strict=True, min_length=1, max_length=128)] = Field(default_factory=list, max_items=64)

    @root_validator(pre=True)
    def new_memory_contract(cls, values):
        if isinstance(values, dict) and "personal_memory" in values:
            raise ValueError("personal_memory 字段已移除，请使用 memory_mode 和记忆管理接口")
        return values

    thinking_enabled: Optional[bool] = Field(None, description="本次是否请求模型思考；模型不支持时不伪造思考内容")
    ui_context: Optional[UIContext] = Field(None, description="当前页面的只读结构化快照，UTF-8 JSON 最大16 KiB")
    display_action: Optional[dict] = Field(None, description="由界面发起的结构化展示动作参数")

    client_capabilities: list[str] = Field(default_factory=list, max_items=32, description="可选展示能力；未声明保留旧版文字回执")

    @validator("client_capabilities", pre=True)
    def _check_capabilities(cls, value):
        if not isinstance(value, list) or len(value) > 32 or any(not isinstance(v, str) or not v or len(v) > 80 for v in value):
            raise ValueError("client_capabilities须为不超过32项的短字符串列表")
        return list(dict.fromkeys(value))

    # ---- 供应商选择（BYOK：用户自备 Key；同一个后端可服务多套 Key）----
    # 这些字段允许前端按请求指定 LLM 供应商，覆盖服务端配置。
    provider: Optional[str] = Field(
        None, description="供应商 id（内置如 deepseek/siliconflow/ollama，或 LLM_PROVIDERS 里自定义的 id）"
    )
    model: Optional[str] = Field(None, description="覆盖该供应商的模型名")
    api: Optional[Literal["auto", "chat_completions", "responses"]] = Field(
        None, description="API 方言：auto 为自动探测（chat.completions 优先，404/405 退 responses）"
    )
    base_url: Optional[str] = Field(None, description="自定义供应商的 base_url（填了即视为临时自定义供应商）")
    # 生成预算：让用户按自己模型的窗口调整（BYOK 场景下 .env 往往不可达，尤其 Android）
    max_tokens: Optional[int] = Field(
        None, ge=64, le=200000, description="本次生成的最大输出 token（含思考）；留空用服务端 LLM_MAX_TOKENS"
    )
    context_tokens: Optional[int] = Field(
        None, ge=1024, le=2000000, description="所用模型的上下文窗口；留空用服务端 LLM_CONTEXT_TOKENS"
    )
    # repr=False：**任何**日志/异常里打印 ChatRequest 都不应带出 Key
    api_key: Optional[str] = Field(None, repr=False, description="用户自带的 API Key（仅随本次请求使用，不落库不写日志）")

    @validator("provider", "model", "base_url", "api_key")
    def _check_optional_text(cls, v: Optional[str]) -> Optional[str]:
        """可选字段统一去空白；并限制长度，避免超长串进入下游/日志。"""
        if v is None:
            return None
        text = str(v).strip()
        if not text:
            return None
        if len(text) > 2000:
            raise ValueError("字段过长（上限 2000 字）")
        return text

    def llm_spec(self) -> dict:
        """给编排层的供应商覆盖描述（键名与 `client.set_active_provider` 对齐）。"""
        return {
            k: v
            for k, v in {
                "provider": self.provider,
                "model": self.model,
                "api": self.api,
                "base_url": self.base_url,
                "api_key": self.api_key,
                "max_tokens": self.max_tokens,
                "context_tokens": self.context_tokens,
                "thinking_enabled": self.thinking_enabled,
            }.items()
            if v is not None and (v or k == "thinking_enabled")
        }

    @validator("message")
    def _check_message(cls, v: str) -> str:
        """空消息与超长消息必须被拒绝（超长输入会直接放大 token 成本与延迟）。

        上限取 `MAX_MESSAGE_CHARS`（默认 2000）：正常提问远低于此值，
        而审计实测过"20 万字符照跑"的情况。
        """
        text = (v or "").strip()
        if not text:
            raise ValueError("message 不能为空")
        limit = get_settings().max_message_chars
        if len(text) > limit:
            raise ValueError(f"message 过长（{len(text)} 字，上限 {limit} 字）")
        return text


# ---- 出参 ----
class SlotValue(BaseModel):
    """抽取出的关键信息槽位。"""

    name: str
    value: Optional[str] = None


class PipelineResult(BaseModel):
    intent: str = Field(..., description="识别出的意图")
    question_type: str = Field(
        "realtime",
        description="问题性质：realtime（须依据检索事实）/ knowledge（可用模型知识）/ mixed",
    )
    slots: list[SlotValue] = Field(default_factory=list)    # 关键信息槽位
    answer: str = ""
    thinking: str = Field("", description="模型思考过程（think 内容，可前端展示）")
    sources: list[str] = Field(default_factory=list)        # 引用的数据来源 URL
    tool_trace: list[str] = Field(default_factory=list)     # 调用的工具与关键操作（调试用）
    process_logs: list[str] = Field(default_factory=list)   # 流程日志：各阶段耗时/工具/计费（可折叠）
    truncated: bool = Field(
        False,
        description="回答是否因输出长度上限被截断（模型 finish_reason=length / 响应 incomplete）。"
                    "为 True 时前端必须如实提示，不能让用户以为是内容写完了。",
    )
    truncate_reason: str | None = Field(
        None,
        description="截断原因：length（长度上限）/ repetition（模型退化成连续重复）。"
                    "两者对用户的意义相反 —— 前者调大上限可解决，后者调大只会重复更久，"
                    "所以必须分开，不能混成一句提示。",
    )
    planner: str = Field(
        "llm-legacy",
        description="决策来源：deterministic（确定性快路径）/ llm-merged（合并调用）/ llm-legacy（两次调用）",
    )
    degraded: bool = Field(
        False,
        description="回答是否由**确定性规则排版**降级产出（模型不可用但检索已完成）。"
                    "为 True 时 answer 不是模型输出、正文首行已自报，客户端必须据此如实标注。",
    )
    usage: dict = Field(default_factory=lambda: {
        "total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0,
    })                                                    # 本请求累计 token（输入/输出/总）
    latency_ms: float = Field(default=0.0, description="本次流水线整体耗时（毫秒）")
    display_results: list[dict] = Field(default_factory=list, description="由工具结构化数据投影的展示结果；旧会话可为空")
