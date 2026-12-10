"""MCP 工具网关服务（:9002）。

一个入口，管住所有工具调用：
    GET  /v1/tools              列出当前用户**有权调用**的工具（供编排层/前端）
    POST /v1/tools/{name}       执行一次工具调用

每次调用都经过同一道闸门（少任何一步都不算通过）：
    鉴权 → 参数校验 → 限流 → 风险判定 → 转发 → 审计
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.app_factory import create_service_app
from eap.db import get_session
from eap.db.models import McpServer, McpSystem, User
from eap.errors import Conflict, Forbidden, InvalidRequest, NotFound, UpstreamError, UpstreamUnavailable
from eap.mcp_gateway import write_approval
from eap.mcp_gateway.registry import (
    RemoteTool,
    ToolRegistry,
    UpstreamConfig,
    build_headers,
    clear_probe_cache,
    load_upstreams,
)
from eap.mcp_gateway.rest import RestToolConfig, call_rest, rest_target_allowed
from eap.mcp_gateway.validator import validate_arguments
from eap.observability.audit_db import record as record_audit
from eap.security import Identity, get_identity
from eap.security.rbac import authorize_tool, load_grants, matches, require_permission, tool_permission
from eap.security.secrets import normalize_secret
from eap.settings import Settings, get_settings

SERVICE = "mcp-gateway"
log = logging.getLogger(__name__)
router = APIRouter(tags=["tools"])


class ServerPatch(BaseModel):
    """服务发布参数。auth_secret 是**只写**字段：传了就更新，读接口永远不回。"""

    base_url: str | None = Field(default=None, max_length=255, description="MCP 服务地址，如 http://10.0.0.8:8080")
    endpoint_url: str | None = Field(default=None, max_length=255)
    transport: str | None = Field(default=None, max_length=16)
    auth_type: str | None = Field(default=None, pattern="^(passthrough|bearer|header|none)$")
    auth_header_name: str | None = Field(default=None, max_length=64)
    auth_secret: str | None = Field(default=None, max_length=512, description="下游凭据明文（仅写入，不回显）")
    display_name: str | None = Field(default=None, max_length=96)
    description: str | None = Field(default=None, max_length=512)
    category: str | None = Field(default=None, max_length=32)
    owner: str | None = Field(default=None, max_length=64)
    docs_url: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    sort_order: int | None = None
    system_name: str | None = Field(default=None, max_length=64)
    published_tools: list[str] | None = None
    rest_tool: RestToolConfig | None = None


class SystemIn(BaseModel):
    name: str = Field(pattern="^[a-z][a-z0-9_-]{1,63}$")
    display_name: str = Field(min_length=1, max_length=96)
    environment: str = Field(default="", max_length=32)
    owner: str = Field(default="", max_length=64)
    enabled: bool = True


@router.put("/v1/admin/mcp/systems/{name}")
async def save_system(
    name: str,
    body: SystemIn,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:mcp:write")),
    create_only: bool = False,
) -> dict:
    if name != body.name:
        raise Conflict("业务系统标识与请求路径不一致")
    row = await session.get(McpSystem, name)
    if row is not None and create_only:
        raise Conflict(f"业务系统标识已存在: {name}")
    if row is None:
        row = McpSystem(name=name)
        session.add(row)
    for field, value in body.model_dump(exclude={"name"}).items():
        setattr(row, field, value)
    await session.commit()
    return {"ok": True, "name": name}


async def _set_connection_policy(session: AsyncSession, row: McpServer, body: ServerPatch) -> None:
    if "endpoint_url" in body.model_fields_set:
        endpoint = (body.endpoint_url or "").strip()
        if endpoint:
            try:
                url = httpx.URL(endpoint)
            except httpx.InvalidURL as exc:
                raise InvalidRequest("连接端点 URL 格式无效") from exc
            if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.fragment or url.query:
                raise InvalidRequest("请输入不含凭据、查询串或片段的 HTTP(S) 端点")
        row.endpoint_url = endpoint or None
    if "system_name" in body.model_fields_set:
        name = body.system_name or None
        if name and await session.get(McpSystem, name) is None:
            raise NotFound(f"业务系统不存在: {name}")
        row.system_name = name
    if "published_tools" in body.model_fields_set:
        row.published_tools = body.published_tools
    if "rest_tool" in body.model_fields_set:
        row.rest_tool = body.rest_tool.model_dump() if body.rest_tool is not None else None


def _validate_rest_connection(row: McpServer, settings: Settings) -> None:
    if row.transport != "rest":
        if row.rest_tool is not None:
            raise InvalidRequest("HTTP API 工具定义需要 HTTP API 连接")
        return
    if not row.rest_tool or not row.system_name or not row.endpoint_url:
        raise InvalidRequest("HTTP API 连接需要所属系统、完整端点和工具定义")
    if row.enabled is not False and not rest_target_allowed(row.endpoint_url, settings.mcp.rest_allowed_origins):
        raise InvalidRequest("HTTP API 端点未列入允许的来源，请联系平台管理员配置 EAP_MCP__REST_ALLOWED_ORIGINS")
    if row.auth_type not in {"bearer", "header", "none"}:
        raise InvalidRequest("HTTP API 连接只支持独立业务凭据或无鉴权")
    if row.auth_type != "none" and not row.auth_secret_ct:
        raise InvalidRequest("请为 HTTP API 连接填写业务凭据")
    if row.auth_type == "header":
        header = (row.auth_header_name or "").lower()
        forbidden = {
            "host",
            "connection",
            "transfer-encoding",
            "content-length",
            "cookie",
            "content-type",
            "accept",
            "forwarded",
            "te",
            "upgrade",
            "trailer",
            "expect",
        }
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]*", header)
            or header in forbidden
            or header.startswith(("proxy-", "x-eap-", "x-forwarded-"))
        ):
            raise InvalidRequest("HTTP API 自定义鉴权头无效或使用了保留名称")
    if row.published_tools is None or any(name != row.rest_tool["name"] for name in row.published_tools):
        raise InvalidRequest("HTTP API 连接只可发布当前配置的工具")


class InvokeIn(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict, description="工具参数，按 input_schema 校验")
    session_id: str = Field(default="", max_length=64)
    run_id: str = Field(default="", max_length=64)


def _registry(request: Request) -> ToolRegistry:
    return request.app.state.tool_registry


async def _upstreams(request: Request, session: AsyncSession) -> list[UpstreamConfig]:
    """DB 优先 + 配置兜底（每次请求取一次，支持界面改完即时生效）。"""
    return await load_upstreams(session, request.app.state.settings)


def _ident(identity: Identity) -> dict[str, str]:
    """把调用方身份以中立的头传给下游，避免下游被迫理解我们的令牌格式。"""
    return {"X-EAP-User-Id": identity.user_id, "X-EAP-Data-Scope": identity.data_scope or ""}


def _trace(request: Request) -> str:
    return getattr(request.state, "trace_id", "") or ""


def _auth_header(request: Request) -> str:
    return request.headers.get("authorization", "")


@router.get("/v1/tools")
async def list_tools(
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    """只返回当前身份被授权的工具。

    这一点很关键：不给模型看它无权调用的工具，避免它反复尝试必然失败的调用，
    也避免把内部工具清单泄露给低权限用户。
    """
    registry = _registry(request)
    tools = await registry.list(await _upstreams(request, session), _auth_header(request), _ident(identity))

    if identity.dev_mode:
        visible = tools
    else:
        grants, is_super = await load_grants(session, identity.user_id)
        visible = [t for t in tools if is_super or matches(grants, tool_permission(t.name))]

    return {
        "count": len(visible),
        "items": [t.to_public() for t in visible],
        "hidden": len(tools) - len(visible),
    }


@router.get("/v1/mcp/servers")
async def list_servers(
    request: Request,
    include_disabled: bool = False,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    """MCP 广场：有哪些服务、每个服务有什么工具、我能不能用。

    展示信息（中文名/分类/负责人/文档）来自 ``mcp_servers`` 表；
    连通性与工具清单来自真实上游探测，所以"能不能用"是实时的，不是写死的。
    """
    registry = _registry(request)
    settings: Settings = request.app.state.settings
    auth = _auth_header(request)

    # 1) 配置里有、表里没有的上游 → 自动补占位记录，保证广场不空
    rows = {r.name: r for r in (await session.execute(select(McpServer))).scalars().all()}
    upstreams = await _upstreams(request, session)
    created = False
    for name in (u.name for u in upstreams):
        if name not in rows:
            row = McpServer(name=name, display_name=name, sort_order=len(rows))
            session.add(row)
            rows[name] = row
            created = True
    if created:
        await session.flush()

    # 2) 先探测连接，成功发现的清单会供广场列表复用。
    names = [cfg.name for cfg in upstreams]
    probes = await asyncio.gather(
        *(registry.check_connection(cfg, auth, _ident(identity), cached=True) for cfg in upstreams)
    )
    probe_map = dict(zip(names, probes, strict=True))

    # 3) 工具清单按发布范围和调用权限展示。
    tools = await registry.list(upstreams, auth, _ident(identity))
    by_upstream: dict[str, list[Any]] = {}
    for t in tools:
        by_upstream.setdefault(t.upstream, []).append(t)

    show_all = settings.mcp.market_show_unauthorized
    if identity.dev_mode:
        grants, is_super = set(), True
    else:
        grants, is_super = await load_grants(session, identity.user_id)
    can_manage = is_super or matches(grants, "admin:mcp:write")

    systems = (await session.scalars(select(McpSystem).order_by(McpSystem.display_name))).all()
    disabled_systems = {system.name for system in systems if not system.enabled}
    items: list[dict[str, Any]] = []
    for name in dict.fromkeys([*names, *(rows if can_manage and include_disabled else ())]):
        row = rows.get(name)
        status, version, health_error, _ = probe_map.get(name, ("offline", "", "请检查端点配置和凭据", []))
        if row and (not row.enabled or row.system_name in disabled_systems):
            status, health_error = "disabled", ""
        server_tools = by_upstream.get(name, [])
        visible = []
        for t in server_tools:
            callable_ = is_super or matches(grants, tool_permission(t.name))
            if not callable_ and not show_all:
                continue
            visible.append(
                {
                    "name": t.name,
                    "description": t.description,
                    "risk": t.risk,
                    "input_schema": t.input_schema,
                    "callable": callable_,
                }
            )
        items.append(
            {
                "name": name,
                "transport": (row.transport if row else "http") or "http",
                "system_name": row.system_name if row else None,
                "display_name": (row.display_name if row else "") or name,
                "description": (row.description if row else "") or "",
                "category": (row.category if row else "") or "未分类",
                "owner": (row.owner if row else "") or "",
                "docs_url": (row.docs_url if row else "") or "",
                "status": status,
                "health_error": health_error,
                "version": version,
                "tool_count": len(server_tools),
                "callable_count": sum(1 for v in visible if v["callable"]),
                "tools": sorted(visible, key=lambda x: x["name"]),
            }
        )

    items.sort(key=lambda x: (x["category"] != "未分类", x["display_name"]))
    return {
        "count": len(items),
        "categories": sorted({i["category"] for i in items}),
        "items": items,
        "supports_rest_tools": True,
        "systems": [
            {
                "name": system.name,
                "display_name": system.display_name,
                "environment": system.environment,
                "owner": system.owner,
                "enabled": system.enabled,
            }
            for system in systems
            if can_manage or any(item["system_name"] == system.name for item in items)
        ],
    }


@router.patch("/v1/mcp/servers/{server_name}")
async def update_server(
    server_name: str,
    body: ServerPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:mcp:write")),
) -> dict:
    """补全广场展示信息（中文名/分类/负责人/文档）。"""
    row = (await session.execute(select(McpServer).where(McpServer.name == server_name))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"MCP 服务不存在: {server_name}")
    if body.base_url is not None:
        body.base_url = _norm_base_url(body.base_url)
    if body.transport and body.transport != row.transport and "rest" in (body.transport, row.transport):
        raise InvalidRequest("连接类型不可更改，请新建连接")
    previous_rest = row.rest_tool
    previous_endpoint = row.endpoint_url
    await _set_connection_policy(session, row, body)
    for field in (
        "base_url",
        "transport",
        "auth_type",
        "auth_header_name",
        "display_name",
        "description",
        "category",
        "owner",
        "docs_url",
        "enabled",
        "sort_order",
    ):
        val = getattr(body, field)
        if val is not None:
            setattr(row, field, val)

    if body.auth_secret is not None:
        # 空字符串=清除凭据；非空=加密落库，只回末 4 位提示
        if body.auth_secret.strip() == "":
            row.auth_secret_ct = ""
            row.auth_secret_hint = ""
        else:
            from eap.security.secrets import SecretBox

            box = SecretBox(request.app.state.settings.security.secret_key.get_secret_value())
            row.auth_secret_ct = box.encrypt(normalize_secret(body.auth_secret))
            # 中性提示：下游密钥不一定以 sk- 开头（可能是内部 appKey）
            row.auth_secret_hint = f"尾号 {body.auth_secret[-4:]}" if len(body.auth_secret) >= 4 else "已配置"

    if row.transport == "rest" and (row.rest_tool != previous_rest or row.endpoint_url != previous_endpoint):
        row.published_tools = []
    _validate_rest_connection(row, request.app.state.settings)
    await session.commit()
    clear_probe_cache()
    return {
        "ok": True,
        "name": server_name,
        "auth_type": row.auth_type,
        "has_secret": bool(row.auth_secret_ct),
        "auth_secret_hint": row.auth_secret_hint,
        "published_tools": row.published_tools,
    }


@router.delete("/v1/mcp/servers/{server_name}")
async def delete_server(
    server_name: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:mcp:write")),
) -> dict:
    """删除已发布的 MCP 服务。

    注意：若该服务地址仍写在配置 ``EAP_MCP__UPSTREAMS`` 里，删除后会被配置兜底
    重新出现 —— 返回值 ``from_config`` 用来提示这一点。
    """
    row = (await session.execute(select(McpServer).where(McpServer.name == server_name))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"MCP 服务不存在: {server_name}")

    from_config = server_name in (request.app.state.settings.mcp.upstreams or {})
    await session.delete(row)
    await session.commit()
    clear_probe_cache()

    await record_audit(
        request.app.state.sessionmaker,
        kind="mcp.server.delete",
        actor=identity.user_id,
        subject=server_name,
        outcome="ok",
        detail={"from_config": from_config},
        trace_id=_trace(request),
    )
    log.info("删除 MCP 服务 name=%s by=%s from_config=%s", server_name, identity.user_id, from_config)
    return {"ok": True, "name": server_name, "from_config": from_config}


def _norm_base_url(url: str) -> str:
    """规范服务地址，容忍常见手填错误。

    * 少 scheme（``10.0.0.8:8080``）→ 补 ``http://``
    * 多写尾斜杠 → 去掉
    * 多写 ``/mcp`` → 去掉（网关会自己拼 /mcp，否则变成 /mcp/mcp）
    """
    u = (url or "").strip()
    if not u:
        return ""
    if not u.lower().startswith(("http://", "https://")):
        u = "http://" + u
    u = u.rstrip("/")
    if u.endswith("/mcp"):
        u = u[: -len("/mcp")].rstrip("/")
    return u


class ServerCreate(ServerPatch):
    name: str = Field(pattern="^[a-z][a-z0-9_]{1,31}$", description="服务标识，小写字母开头，如 ifs")
    display_name: str = Field(max_length=96)


@router.get("/v1/admin/mcp/servers/{server_name}")
async def get_server(
    server_name: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:mcp:write")),
) -> dict:
    """编辑表单回填用。**凭据只回提示，绝不回明文。**"""
    row = (await session.execute(select(McpServer).where(McpServer.name == server_name))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"MCP 服务不存在: {server_name}")
    return {
        "name": row.name,
        "display_name": row.display_name,
        "description": row.description,
        "category": row.category,
        "owner": row.owner,
        "docs_url": row.docs_url,
        "base_url": row.base_url or request.app.state.settings.mcp.upstreams.get(row.name, ""),
        "endpoint_url": row.endpoint_url,
        "system_name": row.system_name,
        "published_tools": row.published_tools,
        "rest_tool": row.rest_tool,
        "transport": row.transport,
        "auth_type": row.auth_type,
        "auth_header_name": row.auth_header_name,
        "has_secret": bool(row.auth_secret_ct),
        "auth_secret_hint": row.auth_secret_hint,
        "enabled": row.enabled,
        "health_status": row.health_status,
        "server_version": row.server_version,
    }


@router.post("/v1/admin/mcp/servers")
async def create_server(
    body: ServerCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:mcp:write")),
) -> dict:
    """发布一个新的 MCP 服务：填地址 + 鉴权方式 + 凭据，保存即可调用，无需重启。"""
    exists = (await session.execute(select(McpServer).where(McpServer.name == body.name))).scalar_one_or_none()
    if exists is not None:
        raise Conflict(f"服务标识已存在: {body.name}")

    body.base_url = _norm_base_url(body.base_url) if body.base_url else body.base_url
    row = McpServer(name=body.name, display_name=body.display_name)
    await _set_connection_policy(session, row, body)
    for field in (
        "base_url",
        "transport",
        "auth_type",
        "auth_header_name",
        "description",
        "category",
        "owner",
        "docs_url",
        "sort_order",
        "enabled",
    ):
        val = getattr(body, field, None)
        if val is not None:
            setattr(row, field, val)
    if body.auth_secret:
        from eap.security.secrets import SecretBox

        box = SecretBox(request.app.state.settings.security.secret_key.get_secret_value())
        row.auth_secret_ct = box.encrypt(normalize_secret(body.auth_secret))
        row.auth_secret_hint = f"尾号 {body.auth_secret[-4:]}" if len(body.auth_secret) >= 4 else "已配置"
    if row.transport == "rest":
        row.published_tools = []
    _validate_rest_connection(row, request.app.state.settings)
    session.add(row)
    await session.commit()
    clear_probe_cache()
    log.info("发布 MCP 服务 name=%s by=%s", body.name, identity.user_id)
    return {
        "ok": True,
        "name": row.name,
        "auth_type": row.auth_type,
        "has_secret": bool(row.auth_secret_ct),
        "auth_secret_hint": row.auth_secret_hint,
    }


@router.post("/v1/admin/mcp/servers/{server_name}/test")
async def test_server(
    server_name: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:mcp:write")),
) -> dict:
    """真连一次：initialize + tools/list，回是否在线、版本、工具数。"""
    cfg = next((u for u in await _upstreams(request, session) if u.name == server_name), None)
    if cfg is None:
        raise NotFound(f"服务未配置地址或未启用: {server_name}")

    auth = _auth_header(request)
    status, version, error, tools = await _registry(request).check_connection(cfg, auth, _ident(identity))

    row = await session.get(McpServer, server_name)
    if row is not None:
        row.health_status = status
        row.server_version = version[:32]
        row.last_checked_at = datetime.now(UTC)
        await session.commit()

    return {
        "ok": status == "online",
        "status": status,
        "version": version,
        "tool_count": len(tools),
        "tools": [tool.to_public() for tool in tools],
        "auth_type": cfg.auth_type,
        "has_secret": bool(cfg.secret),
        "auth_ok": False if "鉴权失败" in error else None,
        "auth_hint": error,
        "error": error,
    }


@router.post("/v1/tools/{tool_name}")
async def invoke_tool(
    tool_name: str,
    body: InvokeIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    registry = _registry(request)
    settings: Settings = request.app.state.settings
    trace_id = _trace(request)
    auth = _auth_header(request)

    # fresh=True：判定风险等级前必须回源，不吃缓存（安全判定不接受陈旧值）
    upstreams = await _upstreams(request, session)
    tool = await registry.find(upstreams, tool_name, auth, _ident(identity))
    if tool is None:
        raise NotFound(f"工具不存在: {tool_name}", details={"hint": "检查工具名或上游 MCP Server 是否在线"})

    # 1) 鉴权。拒绝事件用独立事务落库——业务随后抛错也不会把它回滚掉
    sm = request.app.state.sessionmaker
    try:
        await authorize_tool(session, identity, tool.name, run_id=body.run_id, trace_id=trace_id)
    except Forbidden:
        await record_audit(
            sm,
            kind="tool.denied",
            actor=identity.user_id,
            subject=tool.name,
            outcome="denied",
            detail={"required": tool_permission(tool.name)},
            trace_id=trace_id,
            run_id=body.run_id,
            agent=SERVICE,
        )
        raise

    # 2) 参数校验（在进入网络之前拦住模型生成的脏参数）
    validate_arguments(tool.input_schema, body.arguments, tool.name)

    # 3) 限流（单用户单工具）
    decision = await request.app.state.rate_limiter.acquire(
        f"tool:{identity.user_id}:{tool.name}",
        limit=settings.mcp.rate_limit_per_min,
        window_s=60,
    )
    decision.raise_if_denied(tool.name)

    # 4) 风险判定：写操作必须有人批过「这一次」才放行
    if tool.risk == "write" and settings.mcp.write_requires_approval:
        fingerprint = write_approval.args_fingerprint(body.arguments)
        actionable = await write_approval.find_actionable(
            sm, user_id=identity.user_id, tool=tool.name, fingerprint=fingerprint
        )
        if actionable is None:
            # 没有可执行的审批单：生成（或复用）一张待审批单，然后把门关上
            user = await session.get(User, identity.user_id)
            approval, created = await write_approval.ensure_pending(
                sm,
                user_id=identity.user_id,
                user_name=(user.display_name if user else "") or identity.user_id,
                tool=tool.name,
                fingerprint=fingerprint,
                arguments=body.arguments,
                reason="模型请求执行写操作，需人工确认参数",
                trace_id=trace_id,
            )
            await record_audit(
                sm,
                kind="tool.blocked",
                actor=identity.user_id,
                subject=tool.name,
                outcome="denied",
                detail={
                    "reason": "write_requires_approval",
                    "approval_id": approval.id,
                    "created": created,
                },
                trace_id=trace_id,
                run_id=body.run_id,
                agent=SERVICE,
            )
            raise Conflict(
                write_approval.describe(approval),
                details={
                    "risk": "write",
                    "tool": tool.name,
                    "approval_id": approval.id,
                    "approval_status": "pending",
                    "next_step": "在「审批」页通过后，用相同参数重试",
                },
            )

        # 有已批未消费的单 → 消费掉这一单，然后真的执行
        await write_approval.consume(session, actionable, trace_id=trace_id)
        await record_audit(
            sm,
            kind="tool.approved_exec",
            actor=identity.user_id,
            subject=tool.name,
            outcome="ok",
            detail={"approval_id": actionable.id, "approved_by": actionable.decided_by},
            trace_id=trace_id,
            run_id=body.run_id,
            agent=SERVICE,
        )

    # 5) 转发到下游 MCP Server（透传身份，下游可再做一次校验）
    cfg = next((u for u in upstreams if u.name == tool.upstream), None)
    if cfg is None:
        raise NotFound(f"上游配置丢失: {tool.upstream}")
    try:
        result, elapsed_ms = await _forward(cfg, tool, body, auth, _ident(identity), trace_id)
    except (UpstreamError, UpstreamUnavailable) as exc:
        if cfg.rest_tool is not None:
            await record_audit(
                sm,
                kind="tool.call",
                actor=identity.user_id,
                subject=tool.name,
                outcome="error",
                detail={"upstream": cfg.name, "error": exc.code},
                trace_id=trace_id,
                run_id=body.run_id,
                agent=SERVICE,
            )
        raise
    wf_run_id = _workflow_run_id(result, tool.name)
    if wf_run_id:
        # 后台回填节点明细：不阻塞工具响应，失败也不影响调用结果
        _schedule_dify_backfill(request.app, wf_run_id, trace_id)

    # 6) 审计（成功与失败都记）
    await record_audit(
        sm,
        kind="tool.call",
        actor=identity.user_id,
        subject=tool.name,
        outcome="ok" if result.get("ok") else "error",
        detail={
            "arguments": body.arguments,
            "upstream": tool.upstream,
            "risk": tool.risk,
            "elapsed_ms": elapsed_ms,
            "error": result.get("error"),
            # 关联键：把 Dify 那边的节点级链路挂到这次工具调用下面
            **({"workflow_run_id": wf_run_id} if wf_run_id else {}),
            **({"outputs": result.get("data")} if wf_run_id else {}),
        },
        trace_id=trace_id,
        run_id=body.run_id,
        agent=SERVICE,
    )

    return {
        "tool": tool.name,
        "upstream": tool.upstream,
        "risk": tool.risk,
        "ok": bool(result.get("ok")),
        "result": result,
        "elapsed_ms": elapsed_ms,
        "trace_id": trace_id,
    }


@router.post("/v1/admin/mcp/servers/{server_name}/trial")
async def trial_rest_tool(
    server_name: str,
    body: InvokeIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:mcp:write")),
) -> dict:
    """管理员在发布前验证已保存的只读 HTTP 工具。"""
    cfg = next((u for u in await _upstreams(request, session) if u.name == server_name), None)
    if cfg is None or cfg.rest_tool is None:
        raise NotFound("HTTP API 连接未启用或不可用")
    tool = cfg.configured_tool()
    trace_id = _trace(request)
    settings: Settings = request.app.state.settings
    outcome = "error"
    try:
        validate_arguments(tool.input_schema, body.arguments, tool.name)
        decision = await request.app.state.rate_limiter.acquire(
            f"tool:{identity.user_id}:{tool.name}", limit=settings.mcp.rate_limit_per_min, window_s=60
        )
        decision.raise_if_denied(tool.name)
        result, elapsed_ms = await _forward(cfg, tool, body, "", {}, trace_id)
        outcome = "ok"
        return {"ok": True, "result": result, "elapsed_ms": elapsed_ms, "trace_id": trace_id}
    finally:
        await record_audit(
            request.app.state.sessionmaker,
            kind="tool.trial",
            actor=identity.user_id,
            subject=tool.name,
            outcome=outcome,
            detail={"upstream": cfg.name},
            trace_id=trace_id,
            agent=SERVICE,
        )


async def _forward(
    cfg: UpstreamConfig,
    tool: RemoteTool,
    body: InvokeIn,
    auth: str,
    ident: dict[str, str],
    trace_id: str,
) -> tuple[dict[str, Any], float]:
    if cfg.rest_tool is not None:
        started = time.perf_counter()
        headers = build_headers(cfg, "", None)
        result = await call_rest(cfg.endpoint, cfg.rest_tool, headers, cfg.timeout_s, body.arguments)
        return result, round((time.perf_counter() - started) * 1000.0, 1)

    payload = {
        "jsonrpc": "2.0",
        "id": uuid.uuid4().hex[:8],
        "method": "tools/call",
        "params": {"name": tool.name, "arguments": body.arguments},
    }
    # 鉴权按服务配置注入：passthrough 透传用户令牌；bearer/header 用服务自己的凭据
    headers = build_headers(cfg, auth, ident)
    if body.session_id:
        headers["x-eap-session-id"] = body.session_id
    if body.run_id:
        headers["x-eap-run-id"] = body.run_id

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=20.0) as http:
            resp = await http.post(cfg.endpoint, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise UpstreamUnavailable(f"上游 {tool.upstream} 不可达") from exc

    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    if resp.status_code >= 500:
        raise UpstreamUnavailable(f"上游 {tool.upstream} 返回 {resp.status_code}")
    if resp.status_code >= 400:
        raise UpstreamError(f"上游 {tool.upstream} 返回 {resp.status_code}: {resp.text[:200]}")

    return _parse_result(resp.json()), elapsed_ms


def _ensure_reason(payload: dict[str, Any]) -> dict[str, Any]:
    """ok=False 时必须带原因。

    真机事故：知识库空结果返回 ok=False 且没有 error 字段，
    调用方只能显示"工具执行失败（None）：未返回原因"，排查全靠猜。
    """
    if payload.get("ok") is False and not payload.get("error"):
        payload["error"] = {
            "code": "NO_DETAIL",
            "message": "上游返回失败但未给出原因（检查工具实现是否漏了 error 字段）",
        }
    return payload


def _parse_result(data: dict[str, Any]) -> dict[str, Any]:
    """把 MCP 的 content[] 结构还原成业务结果。"""
    if data.get("error"):
        err = data["error"]
        return {"ok": False, "error": {"code": err.get("code"), "message": err.get("message")}}

    result = data.get("result") or {}
    is_error = bool(result.get("isError"))
    texts = [c.get("text", "") for c in (result.get("content") or []) if c.get("type") == "text"]
    raw = "\n".join(texts)
    if not raw:
        return _ensure_reason({"ok": not is_error, "data": None, "raw": ""})
    try:
        import json

        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            parsed.setdefault("ok", not is_error)
            return parsed
        return {"ok": not is_error, "data": parsed}
    except ValueError:
        return {"ok": not is_error, "raw": raw[:2000]}


def _workflow_run_id(result: dict, tool_name: str) -> str:
    """从工具结果里取 Dify 的 workflow_run_id。

    只认 dify.* 工具：别的上游可能恰好也有同名字段，误判会把无关链路串起来。
    """
    if not tool_name.startswith("dify."):
        return ""
    data = result.get("data") or {}
    if isinstance(data, dict):
        return str(data.get("workflow_run_id") or "")
    return ""


def _schedule_dify_backfill(app, run_id: str, trace_id: str) -> None:
    """后台任务：拉 Dify 节点明细并落库（不阻塞工具响应）。"""
    import asyncio

    settings = app.state.settings
    sm = app.state.sessionmaker
    if not getattr(settings, "dify", None) or not settings.dify.app_id:
        return

    async def _run() -> None:
        from eap.observability.dify_nodes import backfill_nodes
        from eap.servers.dify.console import DifyConsoleClient

        try:
            async with sm() as session:
                await backfill_nodes(
                    session,
                    DifyConsoleClient(settings.dify),
                    run_id=run_id,
                    eap_trace_id=trace_id,
                )
        except Exception:
            # 回填失败不影响主链：链路里少一层明细，比丢一次工具调用轻得多
            log.warning("Dify 节点回填失败 run=%s trace=%s", run_id[:8], trace_id[:8], exc_info=True)

    try:
        asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        log.warning("无事件循环，跳过 Dify 节点回填")


def create_app(settings: Settings | None = None):
    s = settings or get_settings()
    app = create_service_app(service_name=SERVICE, title="EAP MCP Gateway", settings=s)
    app.state.tool_registry = ToolRegistry(timeout_s=s.mcp.timeout_s, ttl_s=s.mcp.discovery_ttl_s)
    app.include_router(router)
    log.info("MCP 网关已挂载，上游: %s", ", ".join(s.mcp.upstreams) or "(未配置)")
    return app


app = create_app()
