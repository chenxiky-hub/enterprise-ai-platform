"""配额与告警的配置接口。

设计取舍：
  * 规则按 (scope, scope_id, period) 唯一 —— 一个对象一个周期只有一条规则，
    多留一条会让"到底哪个生效"变成玄学
  * 返回里带**实时用量与百分比**，管理员不用另开页面算
  * 金额按模型目录价格估算，没配价格就只显示 token（不假装知道钱）
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import App, Department, ModelVendor, QuotaAlert, QuotaRule, User
from eap.errors import Conflict, InvalidRequest, NotFound
from eap.observability.audit_db import record as record_audit
from eap.quotas.service import (
    PERIODS,
    SCOPE_DEPT,
    SCOPE_USER,
    SCOPE_VENDOR,
    used_cost,
    used_tokens,
)
from eap.security import Identity, get_identity
from eap.security.rbac import require_permission

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["quotas"])


class QuotaIn(BaseModel):
    scope: str = Field(pattern="^(vendor|user|app|dept)$")
    scope_id: str = Field(min_length=1, max_length=64)
    period: str = Field(default="day", pattern="^(day|month)$")
    token_limit: int = Field(default=0, ge=0, description="0 表示不限制（仅告警）")
    cost_limit: float = Field(default=0.0, ge=0, description="金额预算（元）；仅 dept 用，0 表示不限制")
    alert_pcts: list[int] = Field(default_factory=lambda: [80, 100], min_length=1, max_length=5)
    enabled: bool = True
    note: str = Field(default="", max_length=255)


class QuotaPatch(BaseModel):
    token_limit: int | None = Field(default=None, ge=0)
    cost_limit: float | None = Field(default=None, ge=0)
    period: str | None = Field(default=None, pattern="^(day|month)$")
    alert_pcts: list[int] | None = Field(default=None, max_length=5)
    enabled: bool | None = None
    note: str | None = Field(default=None, max_length=255)


def _name_of(scope_id: str, names: dict[str, str]) -> str:
    """传 scope_id（厂商名或 user_id），不是 scope 字面量。"""
    return names.get(scope_id, scope_id)


async def _out(session: AsyncSession, rule: QuotaRule, names: dict[str, str]) -> dict:
    used = await used_tokens(session, scope=rule.scope, scope_id=rule.scope_id, period=rule.period)
    pct = round(used * 100 / rule.token_limit, 1) if rule.token_limit else 0.0
    # 金额口径用实测（llm_usage.cost 已按当时单价结算），不再按现价重算——
    # 否则改一次价，历史周期显示的钱会跟着变，对账对不上。
    cost = await used_cost(session, scope=rule.scope, scope_id=rule.scope_id, period=rule.period)
    budget_pct = round(cost * 100 / rule.cost_limit, 1) if rule.cost_limit else 0.0
    try:
        pcts = json.loads(rule.alert_pcts or "[80,100]")
    except ValueError:
        pcts = [80, 100]
    return {
        "id": rule.id,
        "scope": rule.scope,
        "scope_id": rule.scope_id,
        "scope_label": _name_of(rule.scope_id, names),
        "period": rule.period,
        "token_limit": rule.token_limit,
        "cost_limit": rule.cost_limit,
        "alert_pcts": pcts,
        "enabled": rule.enabled,
        "note": rule.note,
        "used_tokens": used,
        "used_pct": pct,
        "used_cost": cost,
        "budget_pct": budget_pct,
    }


async def _scope_names(session: AsyncSession) -> dict[str, str]:
    """把 vendor_id / user_id 翻成人看的名字。"""
    out: dict[str, str] = {}
    for v in (await session.execute(select(ModelVendor))).scalars().all():
        out[v.id] = v.name or v.id
    for u in (await session.execute(select(User))).scalars().all():
        out[u.id] = u.display_name or u.username or u.id
    for a in (await session.execute(select(App))).scalars().all():
        out[a.id] = f"{a.name}（{a.code}）"
    for d in (await session.execute(select(Department))).scalars().all():
        out[d.dept_id] = d.name or d.dept_id
    return out


@router.get("/admin/quotas")
async def list_quotas(
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:quota:read")),
) -> dict:
    rules = (await session.execute(select(QuotaRule).order_by(QuotaRule.scope, QuotaRule.scope_id))).scalars().all()
    names = await _scope_names(session)
    items = [await _out(session, r, names) for r in rules]
    return {
        "count": len(items),
        "items": items,
        "scopes": [SCOPE_VENDOR, SCOPE_USER, "app", SCOPE_DEPT],
        "periods": list(PERIODS),
    }


@router.post("/admin/quotas")
async def create_quota(
    body: QuotaIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:quota:write")),
) -> dict:
    if body.scope == SCOPE_VENDOR:
        exists = (
            await session.execute(select(ModelVendor).where(ModelVendor.name == body.scope_id))
        ).scalar_one_or_none()
        if exists is None:
            raise InvalidRequest(f"厂商不存在：{body.scope_id}")
    elif body.scope == "app":
        exists = (await session.execute(select(App).where(App.id == body.scope_id))).scalar_one_or_none()
        if exists is None:
            raise InvalidRequest(f"应用不存在：{body.scope_id}")
    elif body.scope == SCOPE_DEPT:
        exists = (
            await session.execute(select(Department).where(Department.dept_id == body.scope_id))
        ).scalar_one_or_none()
        if exists is None:
            raise InvalidRequest(f"部门不存在：{body.scope_id}")
    else:
        exists = (await session.execute(select(User).where(User.id == body.scope_id))).scalar_one_or_none()
        if exists is None:
            raise InvalidRequest(f"用户不存在：{body.scope_id}")

    dup = (
        await session.execute(
            select(QuotaRule).where(
                QuotaRule.scope == body.scope,
                QuotaRule.scope_id == body.scope_id,
                QuotaRule.period == body.period,
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise Conflict(
            "该对象在这个周期已有规则",
            details={"rule_id": dup.id, "hint": "直接修改那条规则，或换一个周期"},
        )

    row = QuotaRule(
        id=uuid.uuid4().hex,
        scope=body.scope,
        scope_id=body.scope_id,
        period=body.period,
        token_limit=body.token_limit,
        cost_limit=body.cost_limit,
        alert_pcts=json.dumps(sorted(set(body.alert_pcts))),
        enabled=body.enabled,
        note=body.note,
    )
    session.add(row)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="quota.create",
        actor=identity.user_id,
        subject=f"{body.scope}:{body.scope_id}",
        outcome="ok",
        detail={"period": body.period, "limit": body.token_limit, "cost_limit": body.cost_limit},
    )
    # 立刻评估一次：规则常常是"事后补设"，此时已经超了，页面上要能马上看到告警
    from eap.quotas.service import evaluate_alerts

    await evaluate_alerts(
        request.app.state.sessionmaker,
        user_id=body.scope_id if body.scope == SCOPE_USER else "",
        vendor_id=body.scope_id if body.scope == SCOPE_VENDOR else "",
        extra_scopes=((body.scope, body.scope_id),) if body.scope == SCOPE_DEPT else (),
    )
    names = await _scope_names(session)
    return {"ok": True, **(await _out(session, row, names))}


@router.patch("/admin/quotas/{rule_id}")
async def update_quota(
    rule_id: str,
    body: QuotaPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:quota:write")),
) -> dict:
    row = await session.get(QuotaRule, rule_id)
    if row is None:
        raise NotFound(f"配额规则不存在：{rule_id}")
    if body.token_limit is not None:
        row.token_limit = body.token_limit
    if body.cost_limit is not None:
        row.cost_limit = body.cost_limit
    if body.period is not None:
        row.period = body.period
    if body.alert_pcts is not None:
        row.alert_pcts = json.dumps(sorted(set(body.alert_pcts)))
    if body.enabled is not None:
        row.enabled = body.enabled
    if body.note is not None:
        row.note = body.note
    row.updated_at = datetime.now(UTC)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="quota.update",
        actor=identity.user_id,
        subject=f"{row.scope}:{row.scope_id}",
        outcome="ok",
        detail={"limit": row.token_limit, "cost_limit": row.cost_limit, "enabled": row.enabled},
    )
    from eap.quotas.service import evaluate_alerts

    await evaluate_alerts(
        request.app.state.sessionmaker,
        user_id=row.scope_id if row.scope == SCOPE_USER else "",
        vendor_id=row.scope_id if row.scope == SCOPE_VENDOR else "",
        extra_scopes=((row.scope, row.scope_id),) if row.scope == SCOPE_DEPT else (),
    )
    names = await _scope_names(session)
    return {"ok": True, **(await _out(session, row, names))}


@router.delete("/admin/quotas/{rule_id}")
async def delete_quota(
    rule_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:quota:write")),
) -> dict:
    row = await session.get(QuotaRule, rule_id)
    if row is None:
        raise NotFound(f"配额规则不存在：{rule_id}")
    subject = f"{row.scope}:{row.scope_id}"
    await session.delete(row)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="quota.delete",
        actor=identity.user_id,
        subject=subject,
        outcome="ok",
        detail={},
    )
    return {"ok": True, "id": rule_id}


@router.get("/quotas/me")
async def my_quotas(
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    """我能看到的额度：自己的个人规则 + 所有厂商规则（厂商额度是共用的，知情比不知情好）。"""
    rules = (
        (
            await session.execute(
                select(QuotaRule).where(
                    ((QuotaRule.scope == SCOPE_USER) & (QuotaRule.scope_id == identity.user_id))
                    | (QuotaRule.scope == SCOPE_VENDOR)
                )
            )
        )
        .scalars()
        .all()
    )
    names = await _scope_names(session)
    items = [await _out(session, r, names) for r in rules if r.enabled]
    alerts = (
        await session.execute(
            select(func.count())
            .select_from(QuotaAlert)
            .where(QuotaAlert.acknowledged_at.is_(None), QuotaAlert.scope_id == identity.user_id)
        )
    ).scalar_one() or 0
    return {"count": len(items), "items": items, "my_open_alerts": int(alerts)}


@router.get("/admin/quota-alerts")
async def list_alerts(
    status: str = Query(default="open", pattern="^(open|all)$"),
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:quota:read")),
) -> dict:
    stmt = select(QuotaAlert)
    if status == "open":
        stmt = stmt.where(QuotaAlert.acknowledged_at.is_(None))
    rows = (await session.execute(stmt.order_by(QuotaAlert.created_at.desc()).limit(200))).scalars().all()
    names = await _scope_names(session)
    items = [
        {
            "id": a.id,
            "scope": a.scope,
            "scope_id": a.scope_id,
            "scope_label": names.get(a.scope_id, a.scope_id),
            "period_key": a.period_key,
            "threshold_pct": a.threshold_pct,
            "used_tokens": a.used_tokens,
            "limit_tokens": a.limit_tokens,
            "used_cost": a.used_cost,
            "limit_cost": a.limit_cost,
            "level": a.level,
            "acknowledged_at": a.acknowledged_at.isoformat() if a.acknowledged_at else None,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in rows
    ]
    return {"count": len(items), "items": items, "open": sum(1 for i in items if not i["acknowledged_at"])}


@router.post("/admin/quota-alerts/{alert_id}/ack")
async def ack_alert(
    alert_id: str,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:quota:write")),
) -> dict:
    row = await session.get(QuotaAlert, alert_id)
    if row is None:
        raise NotFound(f"告警不存在：{alert_id}")
    row.acknowledged_at = datetime.now(UTC)
    row.acknowledged_by = identity.user_id
    await session.commit()
    return {"ok": True, "id": alert_id}
