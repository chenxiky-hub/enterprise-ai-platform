"""模型订阅：员工申请使用权，管理员审批。

一句话原则：**订阅的是使用权，不是密钥。**
厂商 API Key 只存在 model_vendors（加密），员工既看不到也不需要，
平台用统一 Key 代为调用，靠订阅关系控制"谁能用哪个模型"。
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import ModelEntry, ModelSubscription, ModelVendor, User
from eap.errors import Conflict, Forbidden, NotFound
from eap.security import Identity, get_identity
from eap.security.rbac import load_grants, require_permission

log = logging.getLogger(__name__)
router = APIRouter(tags=["subscriptions"])

STATUS_LABEL = {
    "pending": "待审批",
    "active": "已开通",
    "rejected": "已驳回",
    "revoked": "已取消",
}


class SubscribeIn(BaseModel):
    note: str = Field(default="", max_length=255, description="申请理由，便于审批判断")


async def _status_map(session: AsyncSession, user_id: str) -> dict[str, str]:
    rows = (
        (await session.execute(select(ModelSubscription).where(ModelSubscription.user_id == user_id))).scalars().all()
    )
    return {r.model_id: r.status for r in rows}


async def _is_super(session: AsyncSession, identity: Identity) -> bool:
    """权限不进 JWT（保证撤权即时生效），所以超级管理员要查库判断。"""
    if identity.dev_mode:
        return True
    _, is_super = await load_grants(session, identity.user_id)
    return is_super


async def ensure_subscribed(session: AsyncSession, identity: Identity, model_id: str) -> None:
    """校验用户是否有权使用某模型。没有就 403 —— 订阅不是摆设。

    免检：超级管理员（含本地 auth.disabled 的开发态）。
    """
    if await _is_super(session, identity):
        return
    sub = (
        await session.execute(
            select(ModelSubscription).where(
                ModelSubscription.user_id == identity.user_id,
                ModelSubscription.model_id == model_id,
                ModelSubscription.status == "active",
            )
        )
    ).scalar_one_or_none()
    if sub is None:
        raise Forbidden(
            f"你还没有订阅模型 {model_id}，请先在「模型订阅」里申请",
            details={"model": model_id, "where": "chat 右侧的模型订阅面板"},
        )


@router.get("/v1/models/available")
async def available_models(
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    """订阅广场：已发布的模型 + 我的订阅状态。"""
    rows = (
        await session.execute(
            select(ModelEntry, ModelVendor)
            .join(ModelVendor, ModelVendor.id == ModelEntry.vendor_id)
            .where(ModelEntry.published.is_(True), ModelEntry.enabled.is_(True), ModelVendor.enabled.is_(True))
            .order_by(ModelVendor.name, ModelEntry.sort_order, ModelEntry.id)
        )
    ).all()
    mine = await _status_map(session, identity.user_id)
    is_admin = await _is_super(session, identity)

    items = []
    for entry, vendor in rows:
        status = "active" if is_admin else mine.get(entry.id, "none")
        items.append(
            {
                "id": entry.id,
                "label": entry.label or entry.model_name,
                "vendor": vendor.name,
                "vendor_display": vendor.name,
                "model_name": entry.model_name,
                "reasoning": entry.reasoning,
                "status": status,  # none/pending/active/rejected/revoked
                "status_label": "可用" if status == "active" else STATUS_LABEL.get(status, "未订阅"),
                "is_default": entry.is_default,
            }
        )
    return {
        "count": len(items),
        "subscribed": sum(1 for i in items if i["status"] == "active"),
        "items": items,
    }


@router.post("/v1/models/{model_id}/subscribe")
async def subscribe(
    model_id: str,
    body: SubscribeIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    entry = await session.get(ModelEntry, model_id)
    if entry is None or not entry.enabled or not entry.published:
        raise NotFound(f"模型不存在或未发布: {model_id}")

    existing = (
        await session.execute(
            select(ModelSubscription).where(
                ModelSubscription.user_id == identity.user_id, ModelSubscription.model_id == model_id
            )
        )
    ).scalar_one_or_none()

    if existing is not None and existing.status in ("pending", "active"):
        raise Conflict(
            f"该模型已{'开通' if existing.status == 'active' else '在审批中'}",
            details={"status": existing.status},
        )

    if existing is None:
        existing = ModelSubscription(
            id=uuid.uuid4().hex,
            user_id=identity.user_id,
            model_id=model_id,
            status="pending",
            note=body.note,
        )
        session.add(existing)
    else:
        # 被驳回/取消后重新申请
        existing.status = "pending"
        existing.note = body.note
        existing.decided_at = None
        existing.decided_by = ""
        existing.updated_at = datetime.now(UTC)
    await session.commit()
    log.info("模型订阅申请 user=%s model=%s", identity.user_id, model_id)
    return {"ok": True, "status": "pending", "label": STATUS_LABEL["pending"]}


@router.delete("/v1/models/{model_id}/subscribe")
async def unsubscribe(
    model_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    row = (
        await session.execute(
            select(ModelSubscription).where(
                ModelSubscription.user_id == identity.user_id, ModelSubscription.model_id == model_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFound("没有这条订阅")
    row.status = "revoked"
    row.updated_at = datetime.now(UTC)
    return {"ok": True, "status": "revoked"}


@router.get("/v1/admin/subscriptions")
async def list_subscriptions(
    request: Request,
    status: str = "pending",
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:model:read")),
) -> dict:
    """管理员：查看订阅申请（默认只看待审批）。"""
    stmt = select(ModelSubscription)
    if status and status != "all":
        stmt = stmt.where(ModelSubscription.status == status)
    rows = (await session.execute(stmt.order_by(ModelSubscription.created_at.desc()).limit(200))).scalars().all()

    models = {m.id: m for m in (await session.execute(select(ModelEntry))).scalars().all()}
    # 审批人要看"谁在申请"，不是一串 u_xxx。
    # 姓名优先取 display_name，退化到 username，最后才用 id（永不显示空）。
    users = {u.id: u for u in (await session.execute(select(User))).scalars().all()}
    out: list[dict[str, Any]] = []
    for r in rows:
        m = models.get(r.model_id)
        u = users.get(r.user_id)
        out.append(
            {
                "id": r.id,
                "user_id": r.user_id,
                "user_name": ((u.display_name or u.username) if u else "") or r.user_id,
                "department": (u.department or "") if u else "",
                "model_id": r.model_id,
                "model_label": (m.label or m.model_name) if m else r.model_id,
                "status": r.status,
                "note": r.note,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "decided_by": r.decided_by,
            }
        )
    return {"count": len(out), "items": out}


class DecideIn(BaseModel):
    approve: bool = Field(description="true 通过，false 驳回")


@router.post("/v1/admin/subscriptions/{sub_id}/decide")
async def decide(
    sub_id: str,
    body: DecideIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:model:write")),
) -> dict:
    row = await session.get(ModelSubscription, sub_id)
    if row is None:
        raise NotFound(f"订阅申请不存在: {sub_id}")
    if row.status != "pending":
        raise Conflict(f"该申请已处理（当前状态 {row.status}）", details={"status": row.status})

    row.status = "active" if body.approve else "rejected"
    row.decided_by = identity.user_id
    row.decided_at = datetime.now(UTC)
    row.updated_at = datetime.now(UTC)
    await session.commit()
    log.info("模型订阅审批 admin=%s sub=%s approve=%s", identity.user_id, sub_id, body.approve)
    return {"ok": True, "status": row.status, "label": STATUS_LABEL[row.status]}
