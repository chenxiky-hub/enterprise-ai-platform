"""用户 / 角色 / 权限 管理接口（RBAC 的运维面）。

设计取舍：
  * **权限码不可在界面里新建** —— 权限码由代码定义（每个接口都要校验它），
    界面上只能给角色勾选。允许手建权限码 = 造出一堆永远没用的死码。
  * **不能把自己锁死** —— 不允许停用自己、不允许摘掉自己的最后一个管理员角色、
    不允许删掉最后一个持有某角色的用户席位。
  * **授权来源可见** —— 角色授予分 manual / dingtalk，界面要能区分，
    不然"为什么他有个角色"永远查不清。
"""

from __future__ import annotations

import logging
from collections import defaultdict

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import Permission, Role, RolePermission, User, UserRole
from eap.errors import Conflict, InvalidRequest, NotFound
from eap.observability.audit_db import record as record_audit
from eap.security import Identity
from eap.security.rbac import load_grants, require_permission

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["rbac"])

# 组织与账号类权限
_P_ADMIN = "admin:user:write"
_P_ROLE = "admin:role:write"


def _group_of(code: str) -> str:
    """权限码分组：menu / admin / tool / agent / 其他。"""
    head = code.split(":", 1)[0]
    return {
        "menu": "菜单可见性",
        "admin": "管理操作",
        "tool": "工具调用",
        "agent": "Agent 使用",
    }.get(head, "其他")


# ---------------------------------------------------------------- 概览
@router.get("/admin/rbac/overview")
async def overview(
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ADMIN)),
) -> dict:
    users = (await session.execute(select(func.count()).select_from(User))).scalar_one()
    roles = (await session.execute(select(func.count()).select_from(Role))).scalar_one()
    perms = (await session.execute(select(func.count()).select_from(Permission))).scalar_one()
    return {"users": users, "roles": roles, "permissions": perms}


# ---------------------------------------------------------------- 权限目录
@router.get("/admin/permissions")
async def list_permissions(
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ROLE)),
) -> dict:
    rows = (await session.execute(select(Permission).order_by(Permission.code))).scalars().all()
    groups: dict[str, list[dict]] = defaultdict(list)
    for p in rows:
        groups[_group_of(p.code)].append({"code": p.code, "description": p.description})
    return {
        "count": len(rows),
        "groups": [{"group": g, "items": items} for g, items in groups.items()],
    }


# ---------------------------------------------------------------- 用户
@router.get("/admin/users")
async def list_users(
    q: str = "",
    status: str = Query(default="", pattern="^(|active|disabled)$"),
    role_code: str = "",
    limit: int = 300,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ADMIN)),
) -> dict:
    stmt = select(User).order_by(User.user_type, User.username)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(User.username.like(like) | User.display_name.like(like) | User.mobile.like(like))
    if status:
        stmt = stmt.where(User.status == status)
    if role_code:
        role = (await session.execute(select(Role).where(Role.code == role_code))).scalar_one_or_none()
        if role is None:
            raise NotFound(f"角色不存在：{role_code}")
        stmt = stmt.where(User.id.in_(select(UserRole.user_id).where(UserRole.role_id == role.id)))
    rows = (await session.execute(stmt.limit(min(limit, 1000)))).scalars().all()

    ids = [u.id for u in rows]
    links = (await session.execute(select(UserRole).where(UserRole.user_id.in_(ids)))).scalars().all() if ids else []
    roles = {r.id: r for r in (await session.execute(select(Role))).scalars().all()}

    by_user: dict[str, list[dict]] = defaultdict(list)
    for link in links:
        r = roles.get(link.role_id)
        if r is not None:
            by_user[link.user_id].append({"id": r.id, "code": r.code, "name": r.name, "source": link.source})

    items = [
        {
            "id": u.id,
            "username": u.username,
            "display_name": u.display_name,
            "user_type": u.user_type,
            "department": u.department,
            "mobile": u.mobile,
            "email": u.email,
            "status": u.status,
            "is_superuser": u.is_superuser,
            "data_scope": u.data_scope,
            "dingtalk_user_id": u.dingtalk_user_id,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
            "roles": by_user.get(u.id, []),
        }
        for u in rows
    ]
    return {"count": len(items), "items": items}


@router.get("/admin/users/{user_id}")
async def user_detail(
    user_id: str,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ADMIN)),
) -> dict:
    u = await session.get(User, user_id)
    if u is None:
        raise NotFound(f"用户不存在：{user_id}")
    grants, is_super = await load_grants(session, u.id)
    links = (await session.execute(select(UserRole).where(UserRole.user_id == u.id))).scalars().all()
    roles = {r.id: r for r in (await session.execute(select(Role))).scalars().all()}
    return {
        "user": {
            "id": u.id,
            "username": u.username,
            "display_name": u.display_name,
            "user_type": u.user_type,
            "department": u.department,
            "mobile": u.mobile,
            "email": u.email,
            "status": u.status,
            "is_superuser": u.is_superuser,
            "data_scope": u.data_scope,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
        },
        "roles": [
            {"id": r.id, "code": r.code, "name": r.name, "source": link.source}
            for link in links
            if (r := roles.get(link.role_id)) is not None
        ],
        "permissions": sorted(grants),
        "is_superuser_effective": is_super,
    }


class UserPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=64)
    status: str | None = Field(default=None, pattern="^(active|disabled)$")
    data_scope: str | None = Field(default=None, max_length=128)
    department: str | None = Field(default=None, max_length=128)


@router.patch("/admin/users/{user_id}")
async def patch_user(
    user_id: str,
    body: UserPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ADMIN)),
) -> dict:
    u = await session.get(User, user_id)
    if u is None:
        raise NotFound(f"用户不存在：{user_id}")

    if body.status == "disabled" and u.id == identity.user_id:
        raise InvalidRequest("不能停用自己（会把当前会话锁死）")

    if body.display_name is not None:
        u.display_name = body.display_name
    if body.data_scope is not None:
        u.data_scope = body.data_scope
    if body.department is not None:
        u.department = body.department
    if body.status is not None and body.status != u.status:
        u.status = body.status
        if body.status == "disabled":
            u.token_version += 1  # 已签发 token 立刻失效

    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="rbac.user.update",
        actor=identity.user_id,
        subject=u.id,
        outcome="ok",
        detail={"status": u.status, "display_name": u.display_name},
    )
    return {"ok": True, "id": u.id, "status": u.status}


class RolesIn(BaseModel):
    role_ids: list[str] = Field(default_factory=list)


@router.put("/admin/users/{user_id}/roles")
async def set_user_roles(
    user_id: str,
    body: RolesIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ADMIN)),
) -> dict:
    """整体替换某人的角色（手工授权，source=manual）。

    只动 manual 的授予：钉钉按部门同步来的角色（source=dingtalk）由同步维护，
    在这里删会被下次同步加回来，反而让人以为没生效。
    """
    u = await session.get(User, user_id)
    if u is None:
        raise NotFound(f"用户不存在：{user_id}")

    wanted = set(body.role_ids)
    known = (
        {r.id for r in (await session.execute(select(Role).where(Role.id.in_(wanted)))).scalars().all()}
        if wanted
        else set()
    )
    unknown = wanted - known
    if unknown:
        raise InvalidRequest(f"角色不存在：{sorted(unknown)}")

    if u.id == identity.user_id:
        # 不允许把自己的管理员角色摘干净
        admin_role = (await session.execute(select(Role).where(Role.code == "platform_admin"))).scalar_one_or_none()
        if admin_role is not None and admin_role.id not in wanted:
            raise InvalidRequest("不能移除自己的平台管理员角色（会把自己锁死）")

    existing = (await session.execute(select(UserRole).where(UserRole.user_id == u.id))).scalars().all()
    manual_now = {link.role_id for link in existing if link.source == "manual"}
    auto_now = {link.role_id for link in existing if link.source != "manual"}

    for link in existing:
        if link.source == "manual" and link.role_id not in wanted:
            await session.delete(link)
    for role_id in wanted - manual_now - auto_now:
        session.add(UserRole(user_id=u.id, role_id=role_id, source="manual"))

    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="rbac.user.roles",
        actor=identity.user_id,
        subject=u.id,
        outcome="ok",
        detail={"roles": sorted(wanted)},
    )
    return {"ok": True, "manual": sorted(wanted), "from_dingtalk": sorted(auto_now)}


# ---------------------------------------------------------------- 角色
@router.get("/admin/roles")
async def list_roles(
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ROLE)),
) -> dict:
    roles = (await session.execute(select(Role).order_by(Role.code))).scalars().all()
    perms = (await session.execute(select(RolePermission))).scalars().all()
    counts = dict((await session.execute(select(UserRole.role_id, func.count()).group_by(UserRole.role_id))).all())
    by_role: dict[str, list[str]] = defaultdict(list)
    for p in perms:
        by_role[p.role_id].append(p.permission_code)
    return {
        "count": len(roles),
        "items": [
            {
                "id": r.id,
                "code": r.code,
                "name": r.name,
                "description": r.description,
                "users": int(counts.get(r.id, 0)),
                "permissions": sorted(by_role.get(r.id, [])),
            }
            for r in roles
        ],
    }


class RoleIn(BaseModel):
    code: str = Field(min_length=2, max_length=64, pattern="^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=255)
    permissions: list[str] = Field(default_factory=list)


class RolePatch(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=255)
    permissions: list[str] | None = None


@router.post("/admin/roles")
async def create_role(
    body: RoleIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ROLE)),
) -> dict:
    dup = (await session.execute(select(Role).where(Role.code == body.code))).scalar_one_or_none()
    if dup is not None:
        raise Conflict(f"角色编码已存在：{body.code}")
    await _assert_permissions(session, body.permissions)

    role = Role(
        id=f"r_{body.code[:48]}",
        code=body.code,
        name=body.name,
        description=body.description,
    )
    session.add(role)
    await session.flush()
    for code in sorted(set(body.permissions)):
        session.add(RolePermission(role_id=role.id, permission_code=code))
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="rbac.role.create",
        actor=identity.user_id,
        subject=body.code,
        outcome="ok",
        detail={"permissions": len(set(body.permissions))},
    )
    return {"ok": True, "id": role.id}


@router.patch("/admin/roles/{role_id}")
async def patch_role(
    role_id: str,
    body: RolePatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ROLE)),
) -> dict:
    role = await session.get(Role, role_id)
    if role is None:
        raise NotFound(f"角色不存在：{role_id}")

    if body.name is not None:
        role.name = body.name
    if body.description is not None:
        role.description = body.description
    if body.permissions is not None:
        awaited = await _assert_permissions(session, body.permissions)
        await session.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
        for code in sorted(awaited):
            session.add(RolePermission(role_id=role.id, permission_code=code))

    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="rbac.role.update",
        actor=identity.user_id,
        subject=role.code,
        outcome="ok",
        detail={"permissions": len(body.permissions or [])},
    )
    return {"ok": True, "id": role.id}


@router.delete("/admin/roles/{role_id}")
async def delete_role(
    role_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission(_P_ROLE)),
) -> dict:
    role = await session.get(Role, role_id)
    if role is None:
        raise NotFound(f"角色不存在：{role_id}")
    if role.code == "platform_admin":
        raise InvalidRequest("平台管理员角色不允许删除")

    holders = (
        await session.execute(select(func.count()).select_from(UserRole).where(UserRole.role_id == role.id))
    ).scalar_one()
    if holders:
        raise Conflict(f"还有 {holders} 个用户持有该角色，请先解除再删除", details={"users": int(holders)})

    await session.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
    await session.delete(role)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="rbac.role.delete",
        actor=identity.user_id,
        subject=role.code,
        outcome="ok",
        detail={},
    )
    return {"ok": True, "id": role_id}


async def _assert_permissions(session: AsyncSession, codes: list[str]) -> set[str]:
    """只允许已登记在权限目录里的码（防止手打错字造出死权限）。"""
    wanted = set(codes)
    if not wanted:
        return wanted
    known = {
        p.code for p in (await session.execute(select(Permission).where(Permission.code.in_(wanted)))).scalars().all()
    }
    unknown = wanted - known
    if unknown:
        raise InvalidRequest(f"未知权限码：{sorted(unknown)}")
    return wanted
