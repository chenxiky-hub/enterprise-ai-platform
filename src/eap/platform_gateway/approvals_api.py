"""审批与权限中心：申请 → 审批 → 生效 → 留痕。

设计取舍（与证据链同一套原则）：

1. **审批通过必须真的生效**。批了但权限没到，等于骗人——所以通过时直接写
   `cx_eap_user_permissions`，而不是"记录一下，请管理员自己去配角色"。
2. **不动角色**。一个人申请工具权限，不该让同角色的所有人都获得——那会把
   "最小权限"变成"最小权限的幻觉"。
3. **每条决定都留痕**：谁申请、理由、谁批、意见、时间、链路 ID，同时写审计。
   审批记录被改，就等于审计链断了一环，所以这里**没有编辑接口**，只有申请与决定。
4. **申请人不能批自己的单**（除超管）：否则"审批"两个字没有意义。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.base import get_session
from eap.db.models import Approval, ModelSubscription, User, UserPermission
from eap.errors import Conflict, Forbidden, InvalidRequest, NotFound
from eap.observability.audit_db import record as record_audit
from eap.observability.tracing import current_trace_id
from eap.security import Identity, get_identity
from eap.security.rbac import authorize_permission, require_permission

router = APIRouter(tags=["approvals"])

# 模型订阅不在 approvals 表里（独立表），但类型筛选要认得这个值，
# 否则前端一切到"模型订阅"就是 400，列表停在旧数据上——看起来像"筛选没生效"。
KINDS = {
    "tool_grant",
    "model_key",
    "skill_grant",
    "perm_grant",
    "write_action",
    "flow_gate",  # 编排人工卡点（v0.82.0）
    "other",
    "model_subscription",
}
CREATE_KINDS = {"tool_grant", "model_key", "skill_grant", "perm_grant", "other"}
STATUSES = {"pending", "approved", "rejected", "cancelled"}


class ApplyIn(BaseModel):
    kind: str = Field(description="tool_grant / model_key / skill_grant / perm_grant / other")
    target: str = Field(min_length=1, max_length=128, description="工具名或权限码")
    reason: str = Field(default="", max_length=500, description="为什么要这个权限（会进审批记录）")
    payload: str = Field(default="", max_length=2000, description="附加上下文（JSON 字符串）")
    model_config = {"extra": "forbid"}


class DecideIn(BaseModel):
    approve: bool = Field(description="true 通过，false 驳回")
    note: str = Field(default="", max_length=500, description="审批意见")
    expires_in_days: int | None = Field(default=None, ge=1, le=3650, description="授予的有效天数；留空=长期有效")
    model_config = {"extra": "forbid"}


async def _audit(
    request: Request,
    *,
    kind: str,
    actor: str,
    subject: str,
    outcome: str,
    detail: dict,
) -> None:
    """写审计（独立事务）。审批留痕不能只靠业务表：
    业务表记"这单怎么走的"，审计表记"谁动了什么"，两处都写才算完整。"""
    sm = getattr(request.app.state, "sessionmaker", None)
    if sm is None:
        return
    await record_audit(
        sm,
        kind=kind,
        actor=actor,
        subject=subject,
        outcome=outcome,
        detail=detail,
        trace_id=current_trace_id(),
        agent="approvals",
    )


def _perm_for(kind: str, target: str) -> str:
    """申请类型 → 通过后要授予的权限码。

    write_action 刻意返回空：它批的是"这一次动到的数据"，
    不是"这个工具以后随便用"——所以不落任何长期权限。
    """
    if kind == "tool_grant":
        return f"tool:{target}:call"
    if kind == "model_key":
        # 密钥申请：通过后允许自助创建平台虚拟 Key（外部供应商等场景）
        return "model:key:create"
    if kind == "skill_grant":
        return f"skill:{target}:use"
    if kind == "write_action":
        return ""
    return target


def _out(a: Approval) -> dict:
    return {
        "id": a.id,
        "kind": a.kind,
        "target": a.target,
        "reason": a.reason,
        "status": a.status,
        "requested_by": a.requested_by,
        "requested_name": a.requested_name,
        "decided_by": a.decided_by,
        "decided_name": a.decided_name,
        "decided_at": a.decided_at.isoformat() if a.decided_at else None,
        "decision_note": a.decision_note,
        "trace_id": a.trace_id,
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


@router.post("/v1/approvals")
async def apply(
    body: ApplyIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    """提交申请。同一人对同一对象的重复申请直接返回已有待审批单（幂等）。"""
    if body.kind not in CREATE_KINDS:
        # model_subscription 是只读筛选值（订阅在独立表），不能用来建单
        raise InvalidRequest(f"kind 必须是 {sorted(CREATE_KINDS)} 之一")

    dup = (
        await session.execute(
            select(Approval).where(
                Approval.requested_by == identity.user_id,
                Approval.kind == body.kind,
                Approval.target == body.target,
                Approval.status == "pending",
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        return {"ok": True, "id": dup.id, "status": dup.status, "duplicated": True}

    user = await session.get(User, identity.user_id)
    row = Approval(
        id=f"ap_{uuid.uuid4().hex[:16]}",
        kind=body.kind,
        target=body.target,
        reason=body.reason,
        payload=body.payload,
        status="pending",
        requested_by=identity.user_id,
        requested_name=(user.display_name if user else "") or identity.user_id,
        trace_id=current_trace_id(),
    )
    session.add(row)
    await session.commit()

    await _audit(
        request,
        kind="approval.apply",
        actor=identity.user_id,
        subject=f"{body.kind}:{body.target}",
        outcome="ok",
        detail={"approval_id": row.id, "reason": body.reason},
    )
    return {"ok": True, "id": row.id, "status": "pending", "duplicated": False}


@router.get("/v1/approvals")
async def list_approvals(
    request: Request,
    scope: str = Query("mine", description="mine=我提的 / pending=待我审批 / all=全部"),
    status: str = Query("", description="pending/approved/rejected，空=全部"),
    kind: str = Query("", description="tool_grant/model_key/skill_grant/write_action，空=全部"),
    limit: int = Query(50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    stmt = select(Approval)
    if kind:
        if kind not in KINDS:
            raise InvalidRequest(f"未知申请类型：{kind}")
        stmt = stmt.where(Approval.kind == kind)
    degraded = False
    scope_note = ""
    if scope == "mine":
        stmt = stmt.where(Approval.requested_by == identity.user_id)
    elif scope in {"pending", "all"}:
        # 待审批/全部属于管理视图。没有审批权时**降级成"只看自己的"**，
        # 而不是 403 —— 403 在界面上表现为"一片空白"，用户会以为自己的单丢了。
        try:
            await authorize_permission(session, identity, "admin:approval:decide")
        except Forbidden:
            degraded = True
            scope_note = "你没有审批权限，只显示你自己提的申请"
            stmt = stmt.where(Approval.requested_by == identity.user_id)
        else:
            # 有审批权也分档：data_scope=dept 的人只看本部门 + 自己，
            # 否则"审批人"就等于"全公司上帝视角"。
            me = await session.get(User, identity.user_id)
            if me is not None and (me.data_scope or "") == "dept":
                mates = (await session.execute(select(User.id).where(User.department == me.department))).scalars().all()
                allowed = set(mates) | {identity.user_id}
                stmt = stmt.where(Approval.requested_by.in_(allowed))
                scope_note = f"你的数据范围是本部门（{me.department or '未设置'}），只显示本部门的申请"
            else:
                scope_note = "全部申请"
    else:
        raise InvalidRequest("scope 必须是 mine / pending / all")

    if status:
        if status not in STATUSES:
            raise InvalidRequest(f"status 必须是 {sorted(STATUSES)} 之一")
        stmt = stmt.where(Approval.status == status)
    if scope == "pending":
        # "待我审批" = 我可以处理的。
        # 自己提的单不在这里：审批自己的申请等于没有审批，
        # 它们属于「我提的申请」，那里能看到进度。
        stmt = stmt.where(Approval.status == "pending", Approval.requested_by != identity.user_id)

    rows = (await session.execute(stmt.order_by(Approval.created_at.desc()).limit(limit))).scalars().all()

    # 申请人姓名兜底：历史单里的 requested_name 可能写过 id（钉钉同步前的账号），
    # 读的时候补一次，避免审批人看到一串 u_xxx 不知道是谁。
    need = {a.requested_by for a in rows if not a.requested_name or a.requested_name == a.requested_by}
    need |= {a.decided_by for a in rows if a.decided_by and (not a.decided_name or a.decided_name == a.decided_by)}
    names: dict[str, str] = {}
    if need:
        us = (await session.execute(select(User).where(User.id.in_(need)))).scalars().all()
        names = {u.id: (u.display_name or u.username or u.id) for u in us}

    items = []
    for a in rows:
        out = _out(a)
        if names and (not out["requested_name"] or out["requested_name"] == a.requested_by):
            out["requested_name"] = names.get(a.requested_by, out["requested_name"])
        if names and out["decided_by"] and (not out["decided_name"] or out["decided_name"] == a.decided_by):
            out["decided_name"] = names.get(a.decided_by, out["decided_name"])
        items.append(out)
    return {"count": len(items), "items": items, "degraded": degraded, "scope_note": scope_note}


@router.get("/v1/approvals/summary")
async def summary(
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    """角标用：我提的待审 + 待我审。"""
    mine = (
        await session.execute(
            select(func.count())
            .select_from(Approval)
            .where(Approval.requested_by == identity.user_id, Approval.status == "pending")
        )
    ).scalar_one()

    can_decide = True
    pending = 0
    model_pending = 0
    try:
        await authorize_permission(session, identity, "admin:approval:decide")
        pending = (
            await session.execute(
                select(func.count())
                .select_from(Approval)
                .where(Approval.status == "pending", Approval.requested_by != identity.user_id)
            )
        ).scalar_one()
        # 模型订阅是独立表的历史流程，但"今天要批几件"必须算在一起，
        # 否则角标显示 0、页面下方却躺着待批的订阅——角标等于在骗人。
        model_pending = (
            await session.execute(
                select(func.count())
                .select_from(ModelSubscription)
                .where(
                    ModelSubscription.status == "pending",
                    ModelSubscription.user_id != identity.user_id,
                )
            )
        ).scalar_one()
    except Forbidden:
        can_decide = False

    return {
        "mine_pending": int(mine),
        "pending_total": int(pending) + int(model_pending),
        "approval_pending": int(pending),
        "model_pending": int(model_pending),
        "can_decide": can_decide,
    }


@router.post("/v1/approvals/{approval_id}/decide")
async def decide(
    approval_id: str,
    body: DecideIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:approval:decide")),
) -> dict:
    """通过 / 驳回。通过时立刻把权限授予申请人（tool_grant / perm_grant）。"""
    row = await session.get(Approval, approval_id)
    if row is None:
        raise NotFound(f"审批单不存在：{approval_id}")
    if row.status != "pending":
        raise Conflict(f"该单已处理（{row.status}），不能重复决定")

    # 审批人 != 申请人，**没有例外**（超管也不行）。
    #
    # 之前给超管留了口子，结果就是"我提的申请"出现在"待我审批"里、
    # 点一下自己批了自己——这条规则的唯一意义就是没有例外。
    # 超管要直接授予权限，走「系统 → 角色/用户」或让另一位审批人处理。
    if row.requested_by == identity.user_id:
        raise Forbidden("不能审批自己提交的申请（请让其他审批人处理）")

    decider = await session.get(User, identity.user_id)

    row.status = "approved" if body.approve else "rejected"
    row.decided_by = identity.user_id
    row.decided_name = (decider.display_name if decider else "") or identity.user_id
    row.decided_at = datetime.now(UTC)
    row.decision_note = body.note

    granted = ""
    if body.approve and row.kind in {"tool_grant", "perm_grant"}:
        code = _perm_for(row.kind, row.target)
        exists = (
            await session.execute(
                select(UserPermission).where(
                    UserPermission.user_id == row.requested_by,
                    UserPermission.permission_code == code,
                )
            )
        ).scalar_one_or_none()
        expires_at = None
        if body.expires_in_days:
            expires_at = datetime.now(UTC) + timedelta(days=body.expires_in_days)
        if exists is None:
            session.add(
                UserPermission(
                    user_id=row.requested_by,
                    permission_code=code,
                    granted_by=identity.user_id,
                    approval_id=row.id,
                    reason=row.reason,
                    expires_at=expires_at,
                )
            )
        elif expires_at is not None:
            # 重复申请同一项时，按新的有效期顺延（不新增行）
            exists.expires_at = expires_at
        granted = code

    await session.commit()

    await _audit(
        request,
        kind="approval.decide",
        actor=identity.user_id,
        subject=f"{row.kind}:{row.target}",
        outcome="ok" if body.approve else "denied",
        detail={
            "approval_id": row.id,
            "requester": row.requested_by,
            "approve": body.approve,
            "note": body.note,
            "granted": granted,
        },
    )
    return {"ok": True, "id": row.id, "status": row.status, "granted": granted}


@router.get("/v1/approvals/user-permissions")
async def my_user_permissions(
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    """看自己因为有审批而额外获得的权限（透明性：授权来源可查）。"""
    rows = (
        (await session.execute(select(UserPermission).where(UserPermission.user_id == identity.user_id)))
        .scalars()
        .all()
    )
    return {
        "count": len(rows),
        "items": [
            {
                "permission_code": r.permission_code,
                "granted_by": r.granted_by,
                "approval_id": r.approval_id,
                "reason": r.reason,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "expires_at": r.expires_at.isoformat() if r.expires_at else None,
            }
            for r in rows
        ],
    }
