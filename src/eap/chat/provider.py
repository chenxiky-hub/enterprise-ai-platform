"""模型接入抽象。

两个实现，边界严格：
  GatewayChatProvider  真调用 llm-gateway（OpenAI 兼容 /chat/completions stream=true），生产唯一选择
  ReplayProvider       契约回放，不调模型。仅 local/dev/test，用于前端联调与契约测试。
                       它会在事件里带 provider=replay，任何界面都不会把它伪装成真实回答。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

from eap.chat.models import Vendor
from eap.errors import InvalidRequest, UpstreamError, UpstreamUnavailable
from eap.settings import Settings

log = logging.getLogger(__name__)

ChunkKind = Literal["reasoning", "text", "tool_call", "degraded"]


@dataclass(slots=True)
class Chunk:
    kind: ChunkKind
    text: str = ""
    tool_name: str = ""
    tool_args: dict[str, Any] | None = None
    tool_call_id: str = ""  # 回填 tool 消息时用来对应，缺失会被上游拒绝
    usage: dict[str, Any] | None = None  # 上游返回的 token 用量（流式需 include_usage）


class ChatProvider(Protocol):
    name: str

    async def stream(self, *, messages: list[dict[str, Any]], model: str) -> AsyncIterator[Chunk]: ...


def resolve_model(model_map: dict[str, str], alias: str) -> str:
    """前端别名 → 厂商真实模型名。

    没配映射时原样透传：这样直接把真实模型名（如 deepseek-chat）当别名用也能跑。
    有映射时，前端永远只说 fast/default/strong，换厂商只改配置。
    """
    return model_map.get(alias, alias)


class GatewayChatProvider:
    """任何 OpenAI 兼容端点（厂商直连或自建网关）。

    请求体只发 ``model``（已由 resolve_model 解析成真实模型名）+ messages + stream=true，
    这是 OpenAI / DeepSeek / Qwen / 智谱 / Moonshot 的公共子集。
    """

    name = "openai"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        temperature: float,
        max_tokens: int,
        timeout_s: float = 120.0,
        include_usage: bool = True,
        extra_headers: dict[str, str] | None = None,
    ):
        self._base = base_url.rstrip("/")
        self._key = api_key
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._timeout = timeout_s
        self._include_usage = include_usage
        self._extra_headers = dict(extra_headers or {})

    async def stream(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str,
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[Chunk]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
            "stream": True,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if self._include_usage:
            # OpenAI 兼容接口只有在流式时显式要求，才会在最后一帧给出 usage。
            # 部分厂商不支持该字段 → 由配置关掉，避免整条链路 400。
            payload["stream_options"] = {"include_usage": True}
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        headers.update(self._extra_headers)
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as http:
                async with http.stream("POST", f"{self._base}/chat/completions", json=payload, headers=headers) as resp:
                    if resp.status_code >= 500:
                        raise UpstreamUnavailable(f"模型网关返回 {resp.status_code}")
                    if resp.status_code >= 400:
                        raise UpstreamError(f"模型网关返回 {resp.status_code}")
                    # tool_calls 在流里是**分片**到达的：id/name 通常只在首片，
                    # arguments 是一段段字符串拼出来的。必须按 index 累积，
                    # 流结束才能解析出完整参数（否则永远只能拿到空 {}）。
                    partial: dict[int, dict[str, Any]] = {}

                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        try:
                            obj = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if obj.get("usage"):
                            yield Chunk(kind="usage", usage=obj["usage"])
                        delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                        if reasoning:
                            yield Chunk(kind="reasoning", text=str(reasoning))
                        if delta.get("content"):
                            yield Chunk(kind="text", text=str(delta["content"]))
                        for tc in delta.get("tool_calls") or []:
                            idx = int(tc.get("index", 0))
                            slot = partial.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                slot["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] = str(fn["name"])
                            if fn.get("arguments"):
                                slot["arguments"] += str(fn["arguments"])

                    for idx in sorted(partial):
                        slot = partial[idx]
                        if not slot["name"]:
                            continue
                        raw_args = slot["arguments"].strip()
                        try:
                            args = json.loads(raw_args) if raw_args else {}
                        except json.JSONDecodeError:
                            log.warning("工具参数不是合法 JSON，按空参数处理: %s", raw_args[:120])
                            args = {}
                        yield Chunk(
                            kind="tool_call",
                            tool_name=slot["name"],
                            tool_args=args if isinstance(args, dict) else {},
                            tool_call_id=slot["id"] or f"call_{idx}",
                        )
        except httpx.TimeoutException as exc:
            raise UpstreamUnavailable("模型网关超时") from exc
        except httpx.TransportError as exc:
            raise UpstreamUnavailable("模型网关不可达") from exc


class ReplayProvider:
    """契约回放：按固定脚本吐事件，用来验证前端渲染与契约顺序。

    不产生任何"模型思考过"的假象——第一帧就带 provider=replay。
    """

    name = "replay"

    SCRIPT: tuple[Chunk, ...] = (
        Chunk(kind="reasoning", text="我先确认一下这个问题的边界……"),
        Chunk(kind="reasoning", text="需要拿真实单据数据，不能凭记忆回答。"),
        Chunk(kind="text", text="这是 **契约回放** 的输出，用于验证前端渲染。\n\n"),
        Chunk(kind="text", text="真实模型尚未接入：`llm-gateway` 当前不可达。"),
    )

    def __init__(self, delay_ms: int = 120) -> None:
        self._delay = max(0, delay_ms) / 1000

    async def stream(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str,
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[Chunk]:
        for chunk in self.SCRIPT:
            if self._delay:
                await asyncio.sleep(self._delay)
            yield chunk


def build_provider_for(settings: Settings, vendor: Vendor) -> ChatProvider:
    """按厂商构造 provider。每轮对话按选中的模型取对应厂商，互不影响。

    选路规则（关键在于**不要让"配了 Key 却没生效"发生**）：

    provider=auto    厂商有 Key → 真调；没 Key → 本地回放（生产环境则报错，绝不静默回放）
    provider=openai  强制真调，缺 Key 明确报错
    provider=replay  强制回放（仅本地契约联调）

    界面上配好 Key 之后无需再改任何开关，下一次对话就是真的。
    """
    mode = settings.chat.provider
    is_prod = settings.environment in ("prod", "production")

    if mode == "replay":
        if is_prod:
            raise InvalidRequest("生产环境禁止契约回放")
        return ReplayProvider(settings.chat.replay_delay_ms)

    if not vendor.api_key:
        if is_prod or mode == "openai":
            raise InvalidRequest(
                f"模型厂商 {vendor.name} 未配置 API Key",
                details={"vendor": vendor.name},
            )
        return ReplayProvider(settings.chat.replay_delay_ms)

    return GatewayChatProvider(
        base_url=vendor.base_url,
        api_key=vendor.api_key,
        temperature=settings.chat.temperature,
        max_tokens=settings.chat.max_tokens,
        timeout_s=vendor.timeout_s,
        extra_headers=vendor.extra_headers,
    )


def build_provider(settings: Settings) -> ChatProvider:  # 兼容旧调用
    if settings.chat.provider == "openai":
        logger_init = settings.chat.model_map
        log.info(
            "模型接入：OpenAI 兼容端点 %s，别名映射 %s",
            settings.chat.base_url or settings.gateway_base_url,
            logger_init or "（原样透传）",
        )
        return GatewayChatProvider(
            settings.chat.base_url or settings.gateway_base_url,
            (settings.chat.api_key or settings.gateway_api_key).get_secret_value(),
            settings.chat.temperature,
            settings.chat.max_tokens,
            settings.chat.timeout_s,
            settings.chat.include_usage,
        )
    return ReplayProvider(settings.chat.replay_delay_ms)
