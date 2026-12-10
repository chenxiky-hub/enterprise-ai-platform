"""钉钉对接接口：同步通讯录、看同步状态、部门树，以及扫码登录。

权限：
  * 同步通讯录      → admin:org:write（管理员）
  * 状态/部门树/成员 → admin:org:read（只读，有菜单即可看）
  * 扫码登录回调     → 公开（无登录态，用 code 换 token）
"""

from __future__ import annotations

import logging
import re
import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import Department, DeptRoleMapping, DingTalkSyncLog, Role, User, UserDepartment
from eap.dingtalk.client import DingTalkClient
from eap.dingtalk.sync import sync as run_sync
from eap.errors import Conflict, InvalidRequest, NotFound
from eap.observability.audit_db import record as record_audit
from eap.security import Identity
from eap.security.rbac import require_permission

ACCESS_TTL_S = 3600
REFRESH_TTL_D = 14

log = logging.getLogger(__name__)



_IP_RE = re.compile(r"request ip=([0-9a-fA-F\.:]+)")


def _sync_hint(errors: list[str]) -> dict[str, str]:
    """把钉钉的报错翻译成"下一步该点什么"。

    通讯录接口的失败里最常见的是 60020（出口 IP 不在白名单）。
    这个错跟域名、跟权限都无关，只跟"哪台机器的公网出口 IP"有关，
    而且**出口 IP 会变**（本机实测从 113.80.103.83 变成过 113.80.104.20）。
    所以把 IP 直接抓出来给运维，比让他们翻日志快得多。
    """
    joined = " ".join(errors or [])
    if "60020" in joined or "IpNotInWhiteList" in joined:
        ip = ""
        m = _IP_RE.search(joined)
        if m:
            ip = m.group(1)
        return {
            "egress_ip": ip,
            "reason": "钉钉服务器出口 IP 白名单不含本机出口 IP（errcode 60020）",
            "action": (
                f"钉钉开放平台 → 应用开发 → 本应用 → 安全设置 → 服务器出口 IP 白名单，"
                f"把 {ip or '本机出口 IP'} 加进去；加完立刻重跑同步即可。"
                "注意：家庭/办公宽带出口 IP 会变，变了要重新加。"
            ),
            "not_related_to": "回调域名/扫码登录白名单——那是登录用的，与拉取通讯录无关",
        }
    if "60011" in joined or "Forbidden.AccessDenied" in joined:
        return {
            "egress_ip": "",
            "reason": "应用缺少通讯录权限，或被企业管理员限制",
            "action": "钉钉开放平台 → 权限管理：申请「通讯录部门信息读权限」「成员信息读权限」，并让管理员审批",
            "not_related_to": "回调域名",
        }
    return {}


router = APIRouter(prefix="/v1", tags=["dingtalk"])

# 扫码 state 防重放（进程内；单机足够，多副本需换 Redis）
_STATES: dict[str, float] = {}
_STATE_TTL = 300


def _client(settings) -> DingTalkClient:
    dt = settings.dingtalk
    return DingTalkClient(
        app_key=dt.app_key,
        app_secret=dt.app_secret.get_secret_value(),
        base_url=dt.base_url,
        timeout_s=dt.timeout_s,
        force_ipv4=dt.force_ipv4,
    )


def _require_configured(settings) -> None:
    if not settings.dingtalk.configured:
        raise InvalidRequest(
            "钉钉未启用",
            details={
                "hint": "在 .env 设置 EAP_DINGTALK__ENABLED=true 与 APP_KEY/APP_SECRET；"
                "secret 只走环境变量，不要提交到 git"
            },
        )


@router.get("/admin/dingtalk/status")
async def dingtalk_status(
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:org:read")),
) -> dict:
    settings = request.app.state.settings
    users = (
        await session.execute(select(func.count()).select_from(User).where(User.user_type == "dingtalk_employee"))
    ).scalar_one()
    depts = (await session.execute(select(func.count()).select_from(Department))).scalar_one()
    last = (
        await session.execute(select(DingTalkSyncLog).order_by(DingTalkSyncLog.started_at.desc()).limit(1))
    ).scalar_one_or_none()
    hint = _sync_hint([(last.error if last else "") or ""])
    return {
        "configured": settings.dingtalk.configured,
        "enabled": settings.dingtalk.enabled,
        "base_url": settings.dingtalk.base_url,
        "app_key_tail": (settings.dingtalk.app_key or "")[-4:],
        "auto_create_users": settings.dingtalk.auto_create_users,
        "default_role": settings.dingtalk.default_role,
        "users": users,
        "departments": depts,
        "egress_ip": hint.get("egress_ip", ""),
        "sync_hint": hint,
        "last_sync": (
            {
                "id": last.id,
                "status": last.status,
                "triggered_by": last.triggered_by,
                "depts": last.depts_synced,
                "created": last.users_created,
                "updated": last.users_updated,
                "disabled": last.users_disabled,
                "error": last.error,
                "started_at": last.started_at.isoformat() if last.started_at else None,
                "finished_at": last.finished_at.isoformat() if last.finished_at else None,
            }
            if last
            else None
        ),
    }


class SyncIn(BaseModel):
    root_dept: str | None = Field(default=None, description="从哪个部门开始，默认 1（根）")


@router.post("/admin/dingtalk/sync")
async def dingtalk_sync(
    body: SyncIn,
    request: Request,
    identity: Identity = Depends(require_permission("admin:org:write")),
) -> dict:
    settings = request.app.state.settings
    _require_configured(settings)
    result = await run_sync(
        request.app.state.sessionmaker,
        _client(settings),
        triggered_by=identity.user_id,
        root_dept=body.root_dept or str(settings.dingtalk.sync_dept_root),
        default_role=settings.dingtalk.default_role,
        disable_missing=settings.dingtalk.sync_disable_missing,
    )
    await record_audit(
        request.app.state.sessionmaker,
        kind="dingtalk.sync",
        actor=identity.user_id,
        subject="org",
        outcome=result.status,
        detail={"depts": result.depts, "created": result.users_created, "updated": result.users_updated},
    )
    payload = result.as_dict()
    hint = _sync_hint(payload.get("errors") or [])
    if hint:
        payload["hint"] = hint
        log.warning("钉钉同步失败：%s → %s", hint.get("reason"), hint.get("action"))
    return payload


@router.get("/admin/dingtalk/departments")
async def departments(
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:org:read")),
) -> dict:
    rows = (await session.execute(select(Department).order_by(Department.path))).scalars().all()
    items = [
        {
            "dept_id": d.dept_id,
            "parent_id": d.parent_id,
            "name": d.name,
            "path": d.path,
            "members": d.member_count,
        }
        for d in rows
    ]
    return {"count": len(items), "items": items}


async def _descendants(session: AsyncSession, dept_id: str) -> set[str]:
    """部门 + 全部下级部门 ID（用于"含子部门"筛选）。"""
    rows = (await session.execute(select(Department))).scalars().all()
    children: dict[str, list[str]] = {}
    for d in rows:
        children.setdefault(d.parent_id, []).append(d.dept_id)
    out: set[str] = {dept_id}
    stack = [dept_id]
    while stack:
        cur = stack.pop()
        for child in children.get(cur, []):
            if child not in out:
                out.add(child)
                stack.append(child)
    return out


@router.get("/admin/dingtalk/users")
async def dingtalk_users(
    q: str = "",
    dept_id: str = "",
    include_children: bool = True,
    limit: int = 500,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:org:read")),
) -> dict:
    """人员列表。dept_id 为空 = 全部；否则只看该部门（可选含子部门）。"""
    stmt = select(User).where(User.user_type == "dingtalk_employee").order_by(User.department, User.display_name)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(User.display_name.like(like) | User.username.like(like) | User.mobile.like(like))

    scope_depts: set[str] = set()
    if dept_id:
        scope_depts = await _descendants(session, dept_id) if include_children else {dept_id}
        stmt = stmt.where(User.id.in_(select(UserDepartment.user_id).where(UserDepartment.dept_id.in_(scope_depts))))

    rows = (await session.execute(stmt.limit(min(limit, 1000)))).scalars().all()
    ids = [r.id for r in rows]
    links = (
        (await session.execute(select(UserDepartment).where(UserDepartment.user_id.in_(ids)))).scalars().all()
        if ids
        else []
    )
    by_user: dict[str, list[str]] = {}
    for link in links:
        by_user.setdefault(link.user_id, []).append(link.dept_id)
    items = [
        {
            "id": r.id,
            "username": r.username,
            "display_name": r.display_name,
            "department": r.department,
            "mobile": r.mobile,
            "email": r.email,
            "status": r.status,
            "dingtalk_user_id": r.dingtalk_user_id,
            "dept_ids": by_user.get(r.id, []),
        }
        for r in rows
    ]
    return {
        "count": len(items),
        "items": items,
        "dept_id": dept_id,
        "include_children": include_children,
        "scope_depts": sorted(scope_depts),
    }


# ---------------------------------------------------------------- 部门 → 角色映射
class MappingIn(BaseModel):
    dept_id: str = Field(min_length=1)
    role_id: str = Field(min_length=1)
    include_children: bool = True
    note: str = ""


@router.get("/admin/org/dept-roles")
async def list_dept_roles(
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:org:read")),
) -> dict:
    rows = (await session.execute(select(DeptRoleMapping).order_by(DeptRoleMapping.dept_id))).scalars().all()
    depts = {d.dept_id: d for d in (await session.execute(select(Department))).scalars().all()}
    roles = {r.id: r for r in (await session.execute(select(Role))).scalars().all()}
    items = [
        {
            "id": m.id,
            "dept_id": m.dept_id,
            "dept_name": depts[m.dept_id].name if m.dept_id in depts else m.dept_id,
            "dept_path": depts[m.dept_id].path if m.dept_id in depts else "",
            "role_id": m.role_id,
            "role_code": roles[m.role_id].code if m.role_id in roles else "",
            "role_label": roles[m.role_id].name if m.role_id in roles else m.role_id,
            "include_children": m.include_children,
            "enabled": m.enabled,
            "note": m.note,
        }
        for m in rows
    ]
    return {
        "count": len(items),
        "items": items,
        "roles": [{"id": r.id, "code": r.code, "label": r.name} for r in roles.values()],
    }


@router.post("/admin/org/dept-roles")
async def create_dept_role(
    body: MappingIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:org:write")),
) -> dict:
    dept = await session.get(Department, body.dept_id)
    if dept is None:
        raise InvalidRequest(f"部门不存在：{body.dept_id}（先同步通讯录）")
    role = await session.get(Role, body.role_id)
    if role is None:
        raise InvalidRequest(f"角色不存在：{body.role_id}")

    dup = (
        await session.execute(
            select(DeptRoleMapping).where(
                DeptRoleMapping.dept_id == body.dept_id, DeptRoleMapping.role_id == body.role_id
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise Conflict("该部门已经有这个角色的映射", details={"mapping_id": dup.id})

    row = DeptRoleMapping(
        id=uuid.uuid4().hex,
        dept_id=body.dept_id,
        role_id=body.role_id,
        include_children=body.include_children,
        note=body.note,
    )
    session.add(row)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="org.dept_role.create",
        actor=identity.user_id,
        subject=f"{dept.name}→{role.code}",
        outcome="ok",
        detail={"include_children": body.include_children},
    )
    return {"ok": True, "id": row.id, "hint": "下次同步生效；也可点「立即同步」立刻应用"}


@router.delete("/admin/org/dept-roles/{mapping_id}")
async def delete_dept_role(
    mapping_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:org:write")),
) -> dict:
    row = await session.get(DeptRoleMapping, mapping_id)
    if row is None:
        raise NotFound(f"映射不存在：{mapping_id}")
    subject = f"{row.dept_id}→{row.role_id}"
    await session.delete(row)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="org.dept_role.delete",
        actor=identity.user_id,
        subject=subject,
        outcome="ok",
        detail={},
    )
    return {"ok": True, "id": mapping_id}
