"""OpenAI 兼容入口：给员工本地工具（Cursor / Cline / Continue）用。

设计要点：
  * 路径就是标准的 ``/v1/chat/completions`` 与 ``/v1/models``，
    这样任何 OpenAI 兼容客户端只要改 base_url + api_key 就能用。
  * 鉴权走虚拟 key（``sk-eap-``），与平台内部的 JWT 完全分离。
  * **真实厂商密钥永不出平台**：客户端只知道自己那把 key。
  * 每次调用都写计量（source=external_api / key_id / client），可归因到人。
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.chat.models import ModelRegistry
from eap.chat.provider import build_provider_for
from eap.chat.registry import get_registry
from eap.db import get_session
from eap.db.models import ModelSubscription
from eap.errors import Forbidden, InvalidRequest
from eap.observability.usage import client_from_key, detect_client, record_usage
from eap.security.api_keys import KeyIdentity, resolve_key
from eap.settings import Settings

log = logging.getLogger(__name__)
router = APIRouter(tags=["openai-compat"])


class ChatIn(BaseModel):
    model: str = ""
    messages: list[dict[str, Any]] = Field(default_factory=list)
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    # 其余字段容忍并忽略（不同客户端会塞各种扩展字段，拒收会直接不可用）
    model_config = {"extra": "allow"}


async def allowed_models(session: AsyncSession, ki: KeyIdentity) -> set[str] | None:
    """该 key 能用哪些模型；None 表示不限制（超管）。"""
    if ki.is_superuser:
        return None
    if ki.allowed_models:
        return set(ki.allowed_models)
    rows = (
        (
            await session.execute(
                select(ModelSubscription.model_id).where(
                    ModelSubscription.user_id == ki.user_id, ModelSubscription.status == "active"
                )
            )
        )
        .scalars()
        .all()
    )
    return set(rows)


def _pick_model(registry: ModelRegistry, requested: str) -> tuple[str, Any, Any]:
    """把客户端传来的 model 解析成 (目录 id, spec, vendor)。未知则 400 并给出可选列表。"""
    if not requested:
        requested = registry.default_id
    try:
        spec, vendor = registry.resolve(requested)
    except Exception as exc:
        raise InvalidRequest(
            f"未知模型: {requested}",
            details={"available": [m["id"] for m in registry.catalog()]},
        ) from exc
    return spec.id, spec, vendor


async def _guard_model(session: AsyncSession, ki: KeyIdentity, model_id: str) -> None:
    allow = await allowed_models(session, ki)
    if allow is not None and model_id not in allow:
        raise Forbidden(
            f"该 API Key 无权使用模型 {model_id}",
            details={"hint": "在平台「模型订阅」里申请，或让管理员放开 key 的模型范围"},
        )


def _client_of(request: Request, key_name: str = "") -> str:
    """UA 优先，认不出时用 Key 名兜底。

    Dify 的 LLM 插件用 OpenAI SDK 调用，UA 是 OpenAI/Python x.y.z，
    和"某个自己写脚本的同事"完全无法区分；而 Key 的名字是我们起的，
    dify-internal 这个名字本身就是最可靠的信号。
    """
    got = detect_client(request.headers.get("user-agent", ""), request.headers.get("x-eap-client", ""))
    if got in ("", "unknown", "openai_sdk", "python"):
        return client_from_key(key_name) or got
    return got


@router.post("/v1/chat/completions")
async def chat_completions(
    body: ChatIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    settings: Settings = request.app.state.settings
    ki = await resolve_key(session, request.headers.get("authorization", ""))
    registry = await get_registry(request)
    model_id, spec, vendor = _pick_model(registry, body.model)
    await _guard_model(session, ki, model_id)
    from eap.quotas.service import check as quota_check

    await quota_check(session, user_id=ki.user_id, vendor_id=spec.vendor, app_id=ki.app_id)

    provider = build_provider_for(settings, vendor)
    messages = body.messages or []
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(datetime.now(UTC).timestamp())
    started = time.perf_counter()
    client_name = _client_of(request, ki.name)

    async def meter(prompt: str, answer: str, usage: dict | None, status: str) -> None:
        from eap.observability.content import record_content
        from eap.observability.usage import cached_tokens_from_usage, estimate_tokens

        # 内容留存：网关是所有入口的必经之路，所以在这里兜住输入输出
        trace = getattr(request.state, "trace_id", "") or ""
        await record_content(
            request.app.state.sessionmaker,
            trace_id=trace,
            user_id=ki.user_id,
            entry="openai_compat",
            model_id=model_id,
            role="user",
            text=prompt,
        )
        if answer:
            await record_content(
                request.app.state.sessionmaker,
                trace_id=trace,
                user_id=ki.user_id,
                entry="openai_compat",
                model_id=model_id,
                role="assistant",
                text=answer,
            )

        est = usage is None
        await record_usage(
            request.app.state.sessionmaker,
            user_id=ki.user_id,
            source="external_api",
            entry="openai_compat",
            key_id=ki.key_id,
            key_prefix=ki.prefix,
            app_id=ki.app_id,
            client=client_name,
            model_id=model_id,
            vendor=spec.vendor,
            model_name=spec.model,
            prompt_tokens=int((usage or {}).get("prompt_tokens") or estimate_tokens(prompt)),
            completion_tokens=int((usage or {}).get("completion_tokens") or estimate_tokens(answer)),
            cached_tokens=cached_tokens_from_usage(usage, int((usage or {}).get("prompt_tokens") or 0)),
            estimated=est,
            latency_ms=int((time.perf_counter() - started) * 1000),
            trace_id=getattr(request.state, "trace_id", "") or "",
            status=status,
        )

    prompt_text = "\n".join(str(m.get("content") or "") for m in messages)

    # ---- 非流式 ----
    if not body.stream:
        parts: list[str] = []
        usage: dict | None = None
        status = "ok"
        try:
            async for chunk in provider.stream(messages=messages, model=spec.model):
                if chunk.kind == "text":
                    parts.append(chunk.text)
                elif chunk.kind == "usage":
                    usage = chunk.usage
        except Exception as exc:
            status = "error"
            log.exception("openai_compat 调用失败")
            await meter(prompt_text, "".join(parts), None, status)
            return JSONResponse(
                status_code=502,
                content={"error": {"message": str(exc)[:300], "type": "upstream_error"}},
            )
        answer = "".join(parts)
        await meter(prompt_text, answer, usage, status)
        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": model_id,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": (usage or {}).get("prompt_tokens", 0),
                "completion_tokens": (usage or {}).get("completion_tokens", 0),
                "total_tokens": (usage or {}).get("total_tokens", 0),
            },
        }

    # ---- 流式（OpenAI SSE 格式）----
    async def gen() -> AsyncIterator[bytes]:
        parts: list[str] = []
        usage: dict | None = None
        status = "ok"
        try:
            async for chunk in provider.stream(messages=messages, model=spec.model):
                if chunk.kind == "text":
                    parts.append(chunk.text)
                    payload = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model_id,
                        "choices": [{"index": 0, "delta": {"content": chunk.text}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
                elif chunk.kind == "reasoning":
                    payload = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model_id,
                        "choices": [{"index": 0, "delta": {"reasoning_content": chunk.text}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
                elif chunk.kind == "usage":
                    usage = chunk.usage
            end = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_id,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(end, ensure_ascii=False)}\n\n".encode()
            yield b"data: [DONE]\n\n"
        except Exception:
            status = "error"
            log.exception("openai_compat 流式失败")
            err = {"error": {"message": "upstream_error", "type": "upstream_error"}}
            yield f"data: {json.dumps(err)}\n\n".encode()
        finally:
            await meter(prompt_text, "".join(parts), usage, status)

    return StreamingResponse(gen(), media_type="text/event-stream")


async def openai_models_payload(session: AsyncSession, ki: KeyIdentity, registry: ModelRegistry) -> dict:
    """给 OpenAI 客户端看的模型清单（只含该 key 能用的）。"""
    allow = await allowed_models(session, ki)
    created = int(datetime.now(UTC).timestamp())
    data = []
    for item in registry.catalog():
        if allow is not None and item["id"] not in allow:
            continue
        data.append(
            {
                "id": item["id"],
                "object": "model",
                "created": created,
                "owned_by": item.get("vendor") or "eap",
            }
        )
    return {"object": "list", "data": data}
