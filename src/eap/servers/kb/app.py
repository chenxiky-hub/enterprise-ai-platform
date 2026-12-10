"""知识库 MCP Server —— 让模型能"查内部资料"。

边界：
  * 本服务只做 MCP 协议 + 可见性过滤 + 审计；
  * 切片与检索逻辑在 ``eap.kb.service``（和平台接口共用同一份实现，
    避免"网页搜索结果"和"模型搜索结果"不一致）；
  * 只读：知识库的写入走平台管理接口，不在这里开写工具。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.app_factory import create_service_app
from eap.contracts import AuditEvent, RunContext, ToolDescriptor, rpc_err, rpc_ok, rpc_tool_result
from eap.db import get_session
from eap.db.models import KbBase
from eap.kb import service as kb
from eap.observability import emit_audit
from eap.security import Identity, get_identity
from eap.security.rbac import authorize_tool
from eap.settings import Settings, get_settings

SERVICE = "mcp-server-kb"
log = logging.getLogger(__name__)

TOOL_SEARCH = ToolDescriptor(
    name="kb.search",
    description=(
        "在企业内部知识库中检索资料（制度、流程、合同条款等），返回带出处的片段。"
        "回答与公司内部规定相关的问题前应先调用本工具，不要凭记忆编造制度条款。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 2, "maxLength": 200, "description": "检索问题或关键词"},
            "base_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "限定检索的知识库 ID；留空表示检索全部可见库",
            },
            "top_k": {"type": "integer", "minimum": 1, "maximum": 10, "description": "返回片段数，默认 5"},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    risk="read",
    upstream="kb",
    tags=("knowledge", "rag"),
)

router = APIRouter()


def _is_admin(identity: Identity) -> bool:
    perms = getattr(identity, "permissions", None) or []
    return "*" in perms or "admin:*" in perms


async def _visible_ids(session: AsyncSession, identity: Identity) -> list[str]:
    """与平台接口同一套规则：private 仅创建者；带数据域的库暂时只对管理员开放。"""
    rows = (await session.execute(select(KbBase).where(KbBase.enabled.is_(True)))).scalars().all()
    out: list[str] = []
    for b in rows:
        if b.visibility == "private" and b.owner_user_id != identity.user_id and not _is_admin(identity):
            continue
        if b.data_domain and not _is_admin(identity):
            continue
        out.append(b.id)
    return out


@router.post("/mcp")
async def mcp(
    request: Request,
    identity: Identity = Depends(get_identity),
    session: AsyncSession = Depends(get_session),
) -> dict:
    body = await request.json()
    method, req_id = body.get("method"), body.get("id")

    ctx = RunContext(
        user_id=identity.user_id,
        session_id=request.headers.get("x-eap-session-id", "default"),
        run_id=request.headers.get("x-eap-run-id") or RunContext(user_id=identity.user_id).run_id,
        trace_id=getattr(request.state, "trace_id", ""),
        data_scope=identity.data_scope,
        roles=identity.roles,
        agent=SERVICE,
    )

    if method == "initialize":
        return rpc_ok(
            req_id,
            {
                "protocolVersion": "2025-06-18",
                "serverInfo": {"name": SERVICE, "version": "0.1.0"},
                "capabilities": {"tools": {}},
            },
        )
    if method == "tools/list":
        return rpc_ok(req_id, {"tools": [TOOL_SEARCH.to_mcp()]})
    if method != "tools/call":
        return rpc_err(req_id, -32601, f"不支持的方法: {method}")

    params = body.get("params") or {}
    if params.get("name") != TOOL_SEARCH.name:
        return rpc_err(req_id, -32601, f"未实现的工具: {params.get('name')}")

    await authorize_tool(session, identity, TOOL_SEARCH.name, run_id=ctx.run_id, trace_id=ctx.trace_id)

    args = params.get("arguments") or {}
    query = str(args.get("query", "")).strip()
    if not (2 <= len(query) <= 200):
        return rpc_err(req_id, -32602, "query 长度非法（2–200）")
    wanted = args.get("base_ids") or []
    top_k = int(args.get("top_k") or 5)
    top_k = max(1, min(top_k, 10))

    allowed = await _visible_ids(session, identity)
    targets = [b for b in wanted if isinstance(b, str) and b in allowed] or allowed
    if not targets:
        payload: dict[str, Any] = {
            "ok": False,
            "data": None,
            "error": {"code": "NO_VISIBLE_BASE", "message": "没有可见的知识库（请先让管理员建库并上传文档）"},
        }
    else:
        try:
            hits = await kb.search(
                session,
                query=query,
                base_ids=targets,
                top_k=top_k,
                roles=list(identity.roles or []),
                user_id=identity.user_id,
                trace_id=ctx.trace_id,  # 模型发起的检索也要进检索日志，否则"优化依据"只剩半张图
            )
        except Exception as exc:
            log.exception("知识库检索失败", extra={"extra_fields": {"query": query}})
            hits = []
            payload = {
                "ok": False,
                "data": None,
                "error": {"code": "SEARCH_FAILED", "message": f"检索失败: {type(exc).__name__}"},
            }
        else:
            payload = {
                # 查不到不是失败：ok=False 会让编排把"没命中"记成节点失败，
                # 整条流程被判 partial —— 真机上就是这样误报的
                "ok": True,
                "count": len(hits),
                "hint": "" if hits else "没有检索到匹配片段（可换关键词或缩小库范围）",
                "data": {
                    "hits": [
                        {
                            "citation": kb.cite(h),
                            "title": h["title"],
                            "heading": h["heading"],
                            "text": h["text"],
                            "score": h["score"],
                        }
                        for h in hits
                    ]
                }
                if hits
                else None,
                "error": "" if hits else "知识库里没有匹配内容（不要编造条款，直接说明未找到）",
            }

    emit_audit(
        AuditEvent(
            kind="tool.call",
            actor=ctx.user_id,
            subject=TOOL_SEARCH.name,
            outcome="ok" if payload.get("ok") else "error",
            trace_id=ctx.trace_id,
            run_id=ctx.run_id,
            agent=SERVICE,
            detail={"query": query[:80], "bases": len(targets)},
        )
    )
    return rpc_ok(req_id, rpc_tool_result(payload))


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = create_service_app(service_name=SERVICE, title="Knowledge Base MCP Server", settings=settings)
    app.include_router(router)
    return app


app = create_app()
