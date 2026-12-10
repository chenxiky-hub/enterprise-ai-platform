"""应用维度治理（B 路线）：给每个调用方一张身份证。

为什么需要这一层（一句话）：
    平台此前只能回答"这个月谁烧了多少钱"，回答不了
    "采购系统调了多少次、占多少成本、是不是被我限了配额"。
    user 是"人"，app 是"系统"；混为一谈就永远算不清账。

四条设计取舍：

1. **code 唯一且不可改**：日志、账单、监控都按它聚合，改名会让历史数据对不上。
   要换名字就新建应用，旧的应用停用——痕迹留在数据里。
2. **不校验"调用方是不是真的那个系统"**：app_id 来自 key 的绑定关系，
   由负责人签发。要更强的身份保证应该上 mTLS / 签名，不是在这里编字段。
3. **key 的 app_id 只能由应用负责人或管理员签发**：否则谁都能把账单挂到别人部门头上，
   成本归因一旦可伪造，账单就没有意义。
4. **应用停用不删数据**：事实表里的 app_id 永远保留，停用只是不允许再签发新 key。
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.base import get_session
from eap.db.models import ApiKey, App, LlmUsage, QuotaRule, User
from eap.errors import Conflict, InvalidRequest, NotFound
from eap.security import Identity
from eap.security.rbac import require_permission

router = APIRouter(prefix="/v1", tags=["apps"])

CODE_RE = re.compile(r"^[a-z][a-z0-9-]{2,31}$")


class AppIn(BaseModel):
    code: str = Field(..., max_length=32, description="应用编码（唯一，小写字母数字与短横线）")
    name: str = Field(..., max_length=64)
    description: str = Field("", max_length=256)
    department: str = Field("", max_length=64)
    owner_user_id: str = Field("", max_length=64, description="负责人；留空=当前用户")


class AppPatch(BaseModel):
    name: str | None = Field(None, max_length=64)
    description: str | None = Field(None, max_length=256)
    department: str | None = Field(None, max_length=64)
    status: Literal["active", "disabled"] | None = None


def _app_dict(a: App) -> dict[str, Any]:
    return {
        "id": a.id,
        "code": a.code,
        "name": a.name,
        "description": a.description,
        "department": a.department,
        "owner_user_id": a.owner_user_id,
        "status": a.status,
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


@router.get("/apps")
async def list_apps(
    q: str = Query("", max_length=64),
    status: str = Query("", max_length=16),
    identity: Identity = Depends(require_permission("admin:app:read")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    stmt = select(App)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(App.name.like(like) | App.code.like(like))
    if status:
        stmt = stmt.where(App.status == status)
    rows = (await session.execute(stmt.order_by(App.created_at.desc()))).scalars().all()

    # 每个应用带上 key 数与近 30 天调用量：列表页要能一眼看出"有没有人真在用"
    since = datetime.now(UTC) - timedelta(days=30)
    usage = {
        aid: {"calls": int(c or 0), "tokens": int(t or 0), "cost": round(float(m or 0), 4)}
        for aid, c, t, m in (
            await session.execute(
                select(
                    LlmUsage.app_id,
                    func.count(),
                    func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                    func.coalesce(func.sum(LlmUsage.cost), 0),
                )
                .where(LlmUsage.created_at >= since, LlmUsage.app_id != "")
                .group_by(LlmUsage.app_id)
            )
        ).all()
    }
    keys = {
        aid: int(n or 0)
        for aid, n in (
            await session.execute(
                select(ApiKey.app_id, func.count())
                .where(ApiKey.status == "active", ApiKey.app_id.is_not(None))
                .group_by(ApiKey.app_id)
            )
        ).all()
    }

    return {
        "items": [
            {
                **_app_dict(a),
                "keys": keys.get(a.id, 0),
                "usage_30d": usage.get(a.id, {"calls": 0, "tokens": 0, "cost": 0}),
            }
            for a in rows
        ]
    }


@router.post("/apps")
async def create_app(
    body: AppIn,
    identity: Identity = Depends(require_permission("admin:app:write")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    code = body.code.strip().lower()
    if not CODE_RE.match(code):
        raise InvalidRequest("应用编码只能是 3–32 位小写字母/数字/短横线，且以字母开头")
    if (await session.execute(select(App).where(App.code == code))).scalar_one_or_none() is not None:
        raise Conflict(f"应用编码已存在：{code}")

    owner = body.owner_user_id or identity.user_id
    user = await session.get(User, owner)
    if user is None:
        raise InvalidRequest("负责人不存在")

    row = App(
        id=f"app_{uuid.uuid4().hex[:16]}",
        code=code,
        name=body.name.strip(),
        description=body.description.strip(),
        department=body.department.strip(),
        owner_user_id=owner,
        status="active",
    )
    session.add(row)
    await session.commit()
    return {"ok": True, "item": _app_dict(row)}


@router.patch("/apps/{app_id}")
async def update_app(
    app_id: str,
    body: AppPatch,
    identity: Identity = Depends(require_permission("admin:app:write")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    row = await session.get(App, app_id)
    if row is None:
        raise NotFound("应用不存在")
    if body.name is not None:
        row.name = body.name.strip()
    if body.description is not None:
        row.description = body.description.strip()
    if body.department is not None:
        row.department = body.department.strip()
    if body.status is not None:
        row.status = body.status
    row.updated_at = datetime.now(UTC)
    await session.commit()
    return {"ok": True, "item": _app_dict(row)}


@router.get("/apps/{app_id}")
async def app_detail(
    app_id: str,
    identity: Identity = Depends(require_permission("admin:app:read")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    row = await session.get(App, app_id)
    if row is None:
        raise NotFound("应用不存在")

    keys = (
        await session.execute(select(ApiKey).where(ApiKey.app_id == app_id).order_by(ApiKey.created_at.desc()))
    ).scalars().all()
    quota = (
        await session.execute(select(QuotaRule).where(QuotaRule.scope == "app", QuotaRule.scope_id == app_id))
    ).scalars().all()
    return {
        "item": _app_dict(row),
        "keys": [
            {
                "id": k.id,
                "name": k.name,
                "prefix": k.prefix,
                "status": k.status,
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            }
            for k in keys
        ],
        "quotas": [
            {"id": q.id, "period": q.period, "token_limit": q.token_limit, "enabled": q.enabled} for q in quota
        ],
    }


@router.get("/admin/usage/by-app")
async def usage_by_app(
    days: int = Query(30, ge=1, le=365),
    identity: Identity = Depends(require_permission("admin:usage:read")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """按应用归因：调用量 / token / 金额 / 平均单次成本 / 最后活跃。

    金额来自"写入时结算"的 cost 字段（按当时单价），不是按现价重算；
    否则调价后历史账单会自己变，财务对不上。
    """
    since = datetime.now(UTC) - timedelta(days=days)
    rows = (
        await session.execute(
            select(
                LlmUsage.app_id,
                func.count(),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                func.coalesce(func.sum(LlmUsage.cost), 0),
                func.max(LlmUsage.created_at),
            )
            .where(LlmUsage.created_at >= since)
            .group_by(LlmUsage.app_id)
            .order_by(func.coalesce(func.sum(LlmUsage.cost), 0).desc())
        )
    ).all()

    apps = {a.id: a for a in (await session.execute(select(App))).scalars().all()}
    items = []
    for app_id, calls, tokens, cost, last in rows:
        app = apps.get(app_id)
        items.append(
            {
                "app_id": app_id,
                "code": app.code if app else "",
                "name": app.name if app else ("平台内对话" if not app_id else "(已删除应用)"),
                "department": app.department if app else "",
                "calls": int(calls or 0),
                "tokens": int(tokens or 0),
                "cost": round(float(cost or 0), 4),
                "avg_cost": round(float(cost or 0) / calls, 6) if calls else 0.0,
                "last_at": last.isoformat() if last else None,
            }
        )

    # 成本合计顺便给出来：财务第一句永远问"总共多少"
    total_cost = round(sum(i["cost"] for i in items), 4)
    return {"days": days, "items": items, "total_cost": total_cost}


@router.get("/admin/usage/app-trend")
async def app_trend(
    days: int = Query(14, ge=1, le=90),
    app_id: str = Query("", max_length=64),
    identity: Identity = Depends(require_permission("admin:usage:read")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """按天趋势：回答"这个应用是稳定在用，还是只在某天试了一下"。"""
    since = datetime.now(UTC) - timedelta(days=days)
    stmt = (
        select(func.date(LlmUsage.created_at), func.count(), func.coalesce(func.sum(LlmUsage.cost), 0))
        .where(LlmUsage.created_at >= since)
        .group_by(func.date(LlmUsage.created_at))
        .order_by(func.date(LlmUsage.created_at))
    )
    if app_id:
        stmt = stmt.where(LlmUsage.app_id == app_id)
    rows = (await session.execute(stmt)).all()
    return {
        "days": days,
        "app_id": app_id,
        "items": [
            {"date": str(d), "calls": int(c or 0), "cost": round(float(m or 0), 4)} for d, c, m in rows
        ],
    }


@router.get("/admin/usage/by-department")
async def usage_by_department(
    days: int = Query(30, ge=1, le=365),
    basis: Literal["app", "user"] = Query("app", description="分摊口径：app=按应用归属部门 / user=按使用人部门"),
    identity: Identity = Depends(require_permission("admin:usage:read")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """按部门分摊成本。

    两个口径都要给，因为它们回答的不是同一个问题：
      * basis=app  ——「采购系统这个月花了多少」（系统成本，用于系统预算）
      * basis=user ——「采购部的人这个月花了多少」（人力成本，用于部门预算）

    同一笔调用在两种口径下可能落在不同部门（跨部门共建的系统），
    所以不能只做一个再乘系数糊过去。
    """
    since = datetime.now(UTC) - timedelta(days=days)

    if basis == "app":
        rows = (
            await session.execute(
                select(
                    App.department,
                    func.count(),
                    func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                    func.coalesce(func.sum(LlmUsage.cost), 0),
                )
                .select_from(LlmUsage)
                .join(App, App.id == LlmUsage.app_id, isouter=True)
                .where(LlmUsage.created_at >= since)
                .group_by(App.department)
            )
        ).all()
        label_of = lambda d: (d or "平台内对话 / 未归因")  # noqa: E731
    else:
        rows = (
            await session.execute(
                select(
                    User.department,
                    func.count(),
                    func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                    func.coalesce(func.sum(LlmUsage.cost), 0),
                )
                .select_from(LlmUsage)
                .join(User, User.id == LlmUsage.user_id, isouter=True)
                .where(LlmUsage.created_at >= since)
                .group_by(User.department)
            )
        ).all()
        label_of = lambda d: (d or "未填部门")  # noqa: E731

    total_cost = sum(float(c or 0) for _, _, _, c in rows) or 0.0
    items = [
        {
            "department": label_of(dept),
            "calls": int(calls or 0),
            "tokens": int(tokens or 0),
            "cost": round(float(cost or 0), 4),
            "share": round(float(cost or 0) / total_cost, 4) if total_cost else 0.0,
        }
        for dept, calls, tokens, cost in rows
    ]
    items.sort(key=lambda i: -i["cost"])

    # 未配价的调用要单独点出来：成本记 0 不等于免费，
    # 不提示的话财务会以为这个部门没花钱（真实的坑：模型目录里只配了 2 个价格）。
    unpriced = (
        await session.execute(
            select(func.count())
            .select_from(LlmUsage)
            .where(LlmUsage.created_at >= since, LlmUsage.cost == 0, LlmUsage.total_tokens > 0)
        )
    ).scalar() or 0

    backfilled = (
        await session.execute(
            select(func.count())
            .select_from(LlmUsage)
            .where(LlmUsage.created_at >= since, LlmUsage.backfilled_at.is_not(None))
        )
    ).scalar() or 0

    return {
        "days": days,
        "basis": basis,
        "items": items,
        "total_cost": round(total_cost, 4),
        "unpriced_calls": int(unpriced),
        "unpriced_hint": "这些调用的模型没配单价，成本按 0 计——不是免费，是没算清楚",
        "backfilled_calls": int(backfilled),
        "backfilled_hint": "这些是价格表建立前的历史调用，按最早已知价估算（非当时结算值）",
    }
