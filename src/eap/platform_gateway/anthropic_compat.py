"""Anthropic Messages API 兼容层（供 Claude Code 等 Anthropic 原生客户端使用）。

为什么需要它：
  平台内部统一走 OpenAI Chat Completions，但 Claude Code 只会说 Anthropic 协议
  （``POST /v1/messages``，SSE 事件名是 message_start / content_block_delta …）。
  没有这一层，Claude Code 连上来就是 405。

设计原则：
  * **不复制业务逻辑**：鉴权、模型白名单、订阅闸门、厂商路由、计量全部复用
    openai_compat 里已有的实现，这里只做协议翻译。
  * 工具调用双向翻译：Anthropic 的 ``tools[].input_schema`` ↔ OpenAI 的
    ``tools[].function.parameters``；``tool_use`` / ``tool_result`` ↔ ``tool_calls`` / ``tool``。
  * 流式按 Anthropic 的事件序列逐块翻译，保持客户端可增量渲染。

已知边界：
  * Anthropic 的 ``thinking`` 块不透传（内部 reasoning 走 delta 但客户端不需要）
  * 图片（image block）暂不转换：企业内网场景以文本为主，需要时再加
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from eap.chat.provider import build_provider_for
from eap.chat.registry import get_registry
from eap.db import get_session
from eap.observability.usage import cached_tokens_from_usage, detect_client, estimate_tokens, record_usage
from eap.platform_gateway.openai_compat import _guard_model, _pick_model
from eap.security.api_keys import resolve_key

log = logging.getLogger(__name__)

router = APIRouter(tags=["anthropic-compat"])


# ---------------------------------------------------------------- 请求契约
class AnthropicMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str | list[dict[str, Any]]


class AnthropicTool(BaseModel):
    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)


class MessagesIn(BaseModel):
    model: str
    max_tokens: int = Field(default=1024, ge=1)
    messages: list[AnthropicMessage]
    system: str | list[dict[str, Any]] | None = None
    stream: bool = False
    temperature: float | None = None
    top_p: float | None = None
    stop_sequences: list[str] | None = None
    tools: list[AnthropicTool] | None = None
    tool_choice: dict[str, Any] | None = None


class CountTokensIn(BaseModel):
    model: str = ""
    messages: list[AnthropicMessage] = Field(default_factory=list)
    system: str | list[dict[str, Any]] | None = None


# ---------------------------------------------------------------- 协议转换
def _system_text(system: str | list[dict[str, Any]] | None) -> str:
    if system is None:
        return ""
    if isinstance(system, str):
        return system
    parts = [b.get("text", "") for b in system if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(p for p in parts if p)


def _to_openai_messages(body: MessagesIn) -> list[dict[str, Any]]:
    """Anthropic messages（含 content blocks）→ OpenAI messages。

    tool_result 必须放在**紧跟 assistant tool_use 之后**的 user 消息里，
    OpenAI 侧对应一条 role=tool 的消息——这里就地展开。
    """
    out: list[dict[str, Any]] = []
    sys_text = _system_text(body.system)
    if sys_text:
        out.append({"role": "system", "content": sys_text})

    for msg in body.messages:
        if isinstance(msg.content, str):
            out.append({"role": msg.role, "content": msg.content})
            continue

        texts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for block in msg.content:
            btype = block.get("type")
            if btype == "text":
                texts.append(block.get("text", ""))
            elif btype == "tool_use":
                tool_calls.append(
                    {
                        "id": block.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                        "type": "function",
                        "function": {
                            "name": block.get("name", ""),
                            "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                        },
                    }
                )
            elif btype == "tool_result":
                content = block.get("content")
                if isinstance(content, list):
                    content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": block.get("tool_use_id", ""),
                        "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
                    }
                )

        if msg.role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": "\n".join(texts) or None}
            if tool_calls:
                entry["tool_calls"] = tool_calls
            out.append(entry)
        elif texts:
            out.append({"role": "user", "content": "\n".join(texts)})
    return out


def _to_openai_tools(tools: list[AnthropicTool] | None) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.input_schema or {"type": "object", "properties": {}},
            },
        }
        for t in tools
    ]


def _stop_reason(finish: str | None, has_tool: bool) -> str:
    if has_tool:
        return "tool_use"
    if finish == "length":
        return "max_tokens"
    if finish == "stop":
        return "end_turn"
    return "end_turn"


# ---------------------------------------------------------------- 路由
@router.post("/v1/messages")
async def messages(
    body: MessagesIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    settings = request.app.state.settings
    # Anthropic 官方协议用 x-api-key，部分客户端（Claude Code 用 ANTHROPIC_AUTH_TOKEN）走 Authorization；
    # 两个都得认，否则"标准客户端"反而连不上。
    auth_header = request.headers.get("authorization", "") or (
        f"Bearer {request.headers.get('x-api-key', '')}" if request.headers.get("x-api-key") else ""
    )
    ki = await resolve_key(session, auth_header)
    registry = await get_registry(request)
    try:
        model_id, spec, vendor = _pick_model(registry, body.model)
    except Exception:
        # Claude Code 默认发 claude-* 型号名；目录里没有时退到平台默认模型，
        # 而不是直接报错——否则用户要改一堆环境变量才能用。
        if body.model.lower().startswith("claude"):
            model_id, spec, vendor = _pick_model(registry, registry.default_id)
            log.info("anthropic 兼容：%s 不在目录，回退默认模型 %s", body.model, model_id)
        else:
            raise
    await _guard_model(session, ki, model_id)
    from eap.quotas.service import check as quota_check

    await quota_check(session, user_id=ki.user_id, vendor_id=spec.vendor, app_id=ki.app_id)

    provider = build_provider_for(settings, vendor)
    messages_oa = _to_openai_messages(body)
    tools_oa = _to_openai_tools(body.tools)
    client_name = detect_client(request.headers.get("user-agent", ""), request.headers.get("x-eap-client", ""))
    if client_name in ("", "unknown", "openai_sdk", "python"):
        from eap.observability.usage import client_from_key

        client_name = client_from_key(getattr(ki, "name", "")) or client_name
    msg_id = f"msg_{uuid.uuid4().hex[:24]}"
    started = time.perf_counter()

    async def meter(prompt: str, answer: str, usage: dict | None) -> None:
        est = usage is None
        u = usage or {}
        # 内容留存 + trace_id：之前这里漏了 trace_id，
        # 导致 Claude Code 的调用在链路页里根本查不到（只有用量、没有链路）。
        from eap.observability.content import record_content

        trace = getattr(request.state, "trace_id", "") or ""
        await record_content(
            request.app.state.sessionmaker,
            trace_id=trace,
            user_id=ki.user_id,
            entry="anthropic_compat",
            model_id=model_id,
            role="user",
            text=prompt,
        )
        if answer:
            await record_content(
                request.app.state.sessionmaker,
                trace_id=trace,
                user_id=ki.user_id,
                entry="anthropic_compat",
                model_id=model_id,
                role="assistant",
                text=answer,
            )
        await record_usage(
            request.app.state.sessionmaker,
            user_id=ki.user_id,
            source="external_api",
            entry="anthropic_compat",
            key_id=ki.key_id,
            app_id=ki.app_id,
            key_prefix=ki.prefix,
            client=client_name or "unknown",
            model_id=model_id,
            vendor=spec.vendor,
            model_name=spec.model,
            prompt_tokens=int(u.get("prompt_tokens") or estimate_tokens(prompt)),
            completion_tokens=int(u.get("completion_tokens") or estimate_tokens(answer)),
            cached_tokens=cached_tokens_from_usage(u, int(u.get("prompt_tokens") or 0)),
            latency_ms=int((time.perf_counter() - started) * 1000),
            estimated=est,
            trace_id=trace,
        )

    prompt_text = _system_text(body.system) + "".join(
        str(m.content) for m in body.messages if isinstance(m.content, str)
    )

    # ---------------- 非流式 ----------------
    if not body.stream:
        texts: list[str] = []
        tool_uses: list[dict[str, Any]] = []
        usage: dict[str, Any] = {}
        finish = None
        async for ch in provider.stream(messages=messages_oa, model=spec.model, tools=tools_oa):
            if ch.kind == "text" and ch.text:
                texts.append(ch.text)
            elif ch.kind == "tool_call":
                tool_uses.append(
                    {
                        "type": "tool_use",
                        "id": ch.tool_call_id or f"toolu_{uuid.uuid4().hex[:20]}",
                        "name": ch.tool_name,
                        "input": ch.tool_args or {},
                    }
                )
            elif ch.kind == "usage" and ch.usage:
                usage = ch.usage
            elif ch.kind == "done":
                finish = ch.text or None

        content: list[dict[str, Any]] = []
        text_all = "".join(texts)
        if text_all:
            content.append({"type": "text", "text": text_all})
        content.extend(tool_uses)

        payload = {
            "id": msg_id,
            "type": "message",
            "role": "assistant",
            "model": model_id,
            "content": content or [{"type": "text", "text": ""}],
            "stop_reason": _stop_reason(finish, bool(tool_uses)),
            "stop_sequence": None,
            "usage": {
                "input_tokens": int(usage.get("prompt_tokens") or estimate_tokens(prompt_text)),
                "output_tokens": int(usage.get("completion_tokens") or estimate_tokens(text_all)),
            },
        }
        await meter(prompt_text, text_all, usage or None)
        return payload

    # ---------------- 流式 ----------------
    async def event_stream() -> AsyncIterator[str]:
        def sse(event: str, data: dict[str, Any]) -> str:
            return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        text_buf: list[str] = []
        out_tokens = 0
        block_index = 0
        text_open = False
        tool_open = False
        finish: str | None = None
        usage: dict[str, Any] = {}

        yield sse(
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": msg_id,
                    "type": "message",
                    "role": "assistant",
                    "model": model_id,
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": estimate_tokens(prompt_text), "output_tokens": 0},
                },
            },
        )

        try:
            async for ch in provider.stream(messages=messages_oa, model=spec.model, tools=tools_oa):
                if ch.kind == "text" and ch.text:
                    if not text_open:
                        yield sse(
                            "content_block_start",
                            {
                                "type": "content_block_start",
                                "index": block_index,
                                "content_block": {"type": "text", "text": ""},
                            },
                        )
                        text_open = True
                    text_buf.append(ch.text)
                    yield sse(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": block_index,
                            "delta": {"type": "text_delta", "text": ch.text},
                        },
                    )
                elif ch.kind == "tool_call":
                    # 有工具调用就先把文本块收掉，再开 tool_use 块
                    if text_open:
                        yield sse("content_block_stop", {"type": "content_block_stop", "index": block_index})
                        text_open = False
                        block_index += 1
                    tool_id = ch.tool_call_id or f"toolu_{uuid.uuid4().hex[:20]}"
                    yield sse(
                        "content_block_start",
                        {
                            "type": "content_block_start",
                            "index": block_index,
                            "content_block": {"type": "tool_use", "id": tool_id, "name": ch.tool_name, "input": {}},
                        },
                    )
                    yield sse(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": block_index,
                            "delta": {
                                "type": "input_json_delta",
                                "partial_json": json.dumps(ch.tool_args or {}, ensure_ascii=False),
                            },
                        },
                    )
                    yield sse("content_block_stop", {"type": "content_block_stop", "index": block_index})
                    block_index += 1
                    tool_open = True
                elif ch.kind == "usage" and ch.usage:
                    usage = ch.usage
                elif ch.kind == "done":
                    finish = ch.text or None

            if text_open:
                yield sse("content_block_stop", {"type": "content_block_stop", "index": block_index})

            out_tokens = int(usage.get("completion_tokens") or estimate_tokens("".join(text_buf)))
            yield sse(
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": _stop_reason(finish, tool_open), "stop_sequence": None},
                    "usage": {"output_tokens": out_tokens},
                },
            )
            yield sse("message_stop", {"type": "message_stop"})
        except Exception as exc:  # 流中途失败：按 Anthropic 的 error 事件收尾
            log.exception("anthropic 兼容流式失败")
            yield sse("error", {"type": "error", "error": {"type": "api_error", "message": str(exc)[:200]}})
        finally:
            await meter(prompt_text, "".join(text_buf), usage or None)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.post("/v1/messages/count_tokens")
async def count_tokens(body: CountTokensIn) -> dict:
    """Claude Code 会在长对话前调这个接口做上下文预算。

    我们不做真实 BPE 分词（厂商各异），用与计量同一套估算口径，
    保证"客户端以为的"和"我们记账的"不会差一个数量级。
    """
    total = estimate_tokens(_system_text(body.system))
    for m in body.messages:
        if isinstance(m.content, str):
            total += estimate_tokens(m.content)
        else:
            total += estimate_tokens(json.dumps(m.content, ensure_ascii=False))
    return {"input_tokens": total}


# 兼容：Claude Code 有时会请求 /v1/models（Anthropic 风格）
@router.get("/v1/models/anthropic")
async def anthropic_models_stub(request: Request) -> dict:
    registry = await get_registry(request)
    items = [
        {"type": "model", "id": e.id, "display_name": e.label or e.id, "created_at": datetime.now(UTC).isoformat()}
        for e in registry.entries
        if e.enabled and e.published
    ]
    return {"data": items, "has_more": False, "first_id": items[0]["id"] if items else None, "last_id": None}


__all__ = ["router"]
