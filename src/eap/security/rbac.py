"""RBAC 权限判定。

权限码格式：<域>:<对象>:<动作>
  tool:ifs.order_status:call   admin:user:write   agent:purchase:use
支持两种通配：全局 "*"，域级 "tool:*"。

关键取舍：权限不进 JWT。令牌只带身份与角色编码，权限每次都从库里读
（后续加 Redis 缓存）。理由：权限变更必须立刻生效，不能让旧 token 继续持有已撤销的权限。
"""

from __future__ import annotations

import logging

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.contracts import AuditEvent
from eap.db.models import Role, RolePermission, User, UserPermission, UserRole
from eap.errors import Forbidden
from eap.observability import emit_audit
from eap.security.deps import Identity

log = logging.getLogger(__name__)


def tool_permission(tool_name: str) -> str:
    return f"tool:{tool_name}:call"


def matches(granted: set[str], required: str) -> bool:
    if "*" in granted or required in granted:
        return True
    domain = required.split(":", 1)[0]
    return f"{domain}:*" in granted


async def load_grants(session: AsyncSession, user_id: str) -> tuple[set[str], bool]:
    """返回 (权限集合, 是否超级管理员)。"""
    user = await session.get(User, user_id)
    if user is None or user.status != "active":
        return set(), False
    if user.is_superuser:
        return {"*"}, True

    rows = await session.execute(
        select(RolePermission.permission_code)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == user_id)
    )
    granted = {r[0] for r in rows}

    # 用户级直授（审批中心批过的工具/权限）。
    # 单独一份而不是改角色：一个人申请不该连带影响同角色的所有人。
    # 过期的直授权限不参与计算（到期自动失效的落地方式：
    # 读时判断，而不是靠定时任务去删 —— 任务挂了权限就永远有效，那更危险）
    extra = await session.execute(
        select(UserPermission.permission_code).where(
            UserPermission.user_id == user_id,
            or_(UserPermission.expires_at.is_(None), UserPermission.expires_at > func.now()),
        )
    )
    granted |= {r[0] for r in extra}
    return granted, False


async def load_role_codes(session: AsyncSession, user_id: str) -> list[str]:
    rows = await session.execute(
        select(Role.code).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == user_id)
    )
    return [r[0] for r in rows]


async def authorize_tool(
    session: AsyncSession, identity: Identity, tool_name: str, *, run_id: str = "", trace_id: str = ""
) -> None:
    """工具级授权。拒绝时先落审计再抛错——审计不能因为拒绝而丢失。"""
    if identity.dev_mode:
        log.warning("auth.disabled：跳过工具鉴权（仅本地开发）tool=%s", tool_name)
        return
    required = tool_permission(tool_name)
    grants, is_super = await load_grants(session, identity.user_id)
    if is_super or matches(grants, required):
        return
    emit_audit(
        AuditEvent(
            kind="tool.denied",
            actor=identity.user_id,
            subject=tool_name,
            outcome="denied",
            trace_id=trace_id,
            run_id=run_id,
            agent="mcp-gateway",
            detail={"required": required},
        )
    )
    # 说明：拒绝事件的落库在 MCP 网关侧用**独立事务**完成（见 audit_db.record）。
    # 不在这里写，因为这里用的是业务 session，调用方随后 raise 会把审计一起回滚。
    log.warning("工具授权拒绝 user=%s tool=%s", identity.user_id, tool_name)
    raise Forbidden(f"无权调用工具 {tool_name}", details={"required": required})


async def authorize_permission(session: AsyncSession, identity: Identity, code: str) -> None:
    if identity.dev_mode:
        log.warning("auth.disabled：跳过权限校验（仅本地开发）code=%s", code)
        return
    grants, is_super = await load_grants(session, identity.user_id)
    if is_super or matches(grants, code):
        return
    raise Forbidden(f"缺少权限 {code}", details={"required": code})


def require_permission(code: str):
    """FastAPI 依赖工厂：用于管理类接口。"""
    from fastapi import Depends

    from eap.db import get_session
    from eap.security.deps import get_identity

    async def _dep(
        identity: Identity = Depends(get_identity), session: AsyncSession = Depends(get_session)
    ) -> Identity:
        await authorize_permission(session, identity, code)
        return identity

    return _dep
