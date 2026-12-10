"""IFS MCP Server —— 只读。

边界：本服务只做 MCP 协议处理、数据权限过滤、审计；取数委托 IFSClient。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from sqlalchemy.ext.asyncio import AsyncSession

from eap.app_factory import create_service_app
from eap.contracts import AuditEvent, RunContext, ToolDescriptor, rpc_err, rpc_ok, rpc_tool_result
from eap.db import get_session
from eap.observability import emit_audit
from eap.security import Identity, get_identity
from eap.security.rbac import authorize_tool
from eap.servers.ifs.client import IFSClient, build_ifs_client
from eap.settings import Settings, get_settings

SERVICE = "mcp-server-ifs"
log = logging.getLogger(__name__)

TOOL_ORDER_STATUS = ToolDescriptor(
    name="ifs.order_status",
    description="查询 IFS 中的采购订单/备货需求状态。只读。",
    input_schema={
        "type": "object",
        "properties": {
            "order_no": {"type": "string", "minLength": 4, "maxLength": 32, "description": "单号，如 PO202403210003"}
        },
        "required": ["order_no"],
        "additionalProperties": False,
    },
    risk="read",
    upstream="ifs",
    tags=("procurement",),
)

router = APIRouter()


def _scope_allows(row: dict[str, Any], data_scope: str) -> bool:
    """最小数据权限：warehouse=NB 形式。生产由统一身份中心签发 scope。"""
    if not data_scope:
        return True
    for part in data_scope.split(";"):
        if "=" in part:
            key, value = part.split("=", 1)
            if key.strip() == "warehouse" and row.get("warehouse") != value.strip():
                return False
    return True


@router.post("/mcp")
async def mcp(
    request: Request, identity: Identity = Depends(get_identity), session: AsyncSession = Depends(get_session)
) -> dict:
    body = await request.json()
    method, req_id = body.get("method"), body.get("id")
    # 身份来自令牌，data_scope 也来自令牌 —— 请求头不可伪造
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
        # 未配置时给空清单：让模型看见一个必然失败的工具，比看不见更糟
        if getattr(request.app.state.ifs_client, "mode", "") == "unconfigured":
            return rpc_ok(req_id, {"tools": []})
        return rpc_ok(req_id, {"tools": [TOOL_ORDER_STATUS.to_mcp()]})
    if method != "tools/call":
        return rpc_err(req_id, -32601, f"不支持的方法: {method}")

    params = body.get("params") or {}
    if params.get("name") != TOOL_ORDER_STATUS.name:
        return rpc_err(req_id, -32601, f"未实现的工具: {params.get('name')}")

    await authorize_tool(session, identity, TOOL_ORDER_STATUS.name, run_id=ctx.run_id, trace_id=ctx.trace_id)

    args = params.get("arguments") or {}
    order_no = str(args.get("order_no", ""))
    if not (4 <= len(order_no) <= 32):
        return rpc_err(req_id, -32602, "order_no 长度非法")

    client: IFSClient = request.app.state.ifs_client
    try:
        payload = await client.get_order_status(order_no, ctx)
    except Exception as exc:
        log.exception("IFS 查询失败", extra={"extra_fields": {"order_no": order_no}})
        payload = {"ok": False, "data": None, "error": f"IFS 查询失败: {type(exc).__name__}"}

    if payload.get("ok") and not _scope_allows(payload["data"], ctx.data_scope):
        payload = {"ok": False, "data": None, "error": f"超出数据范围（{ctx.data_scope}）"}

    payload["meta"] = {"scope": ctx.data_scope or "(未限定)", "contract": "1.0.0"}
    emit_audit(
        AuditEvent(
            kind="tool.call",
            actor=ctx.user_id,
            subject=TOOL_ORDER_STATUS.name,
            outcome="ok" if payload["ok"] else "error",
            trace_id=ctx.trace_id,
            run_id=ctx.run_id,
            agent=SERVICE,
            detail={"order_no": order_no, "scope": ctx.data_scope},
        )
    )
    return rpc_ok(req_id, rpc_tool_result(payload))


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = create_service_app(service_name=SERVICE, title="IFS MCP Server", settings=settings)
    app.state.ifs_client = build_ifs_client(settings)
    app.include_router(router)
    return app


app = create_app()
