"""用量统计：按来源/人/模型/客户端归因。

回答的是运营最关心的问题：
  * 平台内对话与下发的 key 各占多少流量？
  * 哪把 key、哪个人、在什么工具上最费？
  * 哪些模型的调用实际是估算值（不能拿去做成本结算）？
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import Integer, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import ApiKey, LlmUsage
from eap.observability.usage import client_label
from eap.security import Identity, get_identity
from eap.security.rbac import require_permission

log = logging.getLogger(__name__)
router = APIRouter(tags=["usage"])

GroupBy = Literal["source", "entry", "key", "user", "model", "client", "app"]


@router.get("/v1/admin/usage/summary")
async def usage_summary(
    request: Request,
    days: int = Query(default=7, ge=1, le=90),
    group_by: GroupBy = Query(default="source"),
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:read")),
) -> dict:
    since = datetime.now(UTC) - timedelta(days=days)
    # group_by=app 走单独的 join：只有 Key 名字才能回答"这是谁在用"
    # （key_prefix 是一段哈希前缀，人认不出来；client 来自 UA，Dify/Cursor 都可能落到 unknown）
    if group_by == "app":
        rows = (
            await session.execute(
                select(
                    func.coalesce(ApiKey.name, "平台内部").label("g"),
                    func.count().label("calls"),
                    func.coalesce(func.sum(LlmUsage.prompt_tokens), 0).label("pt"),
                    func.coalesce(func.sum(LlmUsage.completion_tokens), 0).label("ct"),
                    func.coalesce(func.sum(LlmUsage.total_tokens), 0).label("tt"),
                    func.sum(func.cast(LlmUsage.estimated, Integer)).label("est"),
                )
                .select_from(LlmUsage)
                .outerjoin(ApiKey, ApiKey.id == LlmUsage.key_id)
                .where(LlmUsage.created_at >= since)
                .group_by("g")
                .order_by(func.sum(LlmUsage.total_tokens).desc())
            )
        ).all()
        items = [
            {
                "group": r.g or "(空)",
                "calls": int(r.calls),
                "prompt_tokens": int(r.pt),
                "completion_tokens": int(r.ct),
                "total_tokens": int(r.tt),
                "estimated_calls": int(r.est or 0),
            }
            for r in rows
        ]
        return {
            "days": days,
            "group_by": group_by,
            "total_tokens": sum(i["total_tokens"] for i in items),
            "total_calls": sum(i["calls"] for i in items),
            "items": items,
        }

    col = {
        "source": LlmUsage.source,
        "entry": LlmUsage.entry,
        "key": LlmUsage.key_prefix,
        "user": LlmUsage.user_id,
        "model": LlmUsage.model_id,
        "client": LlmUsage.client,
    }[group_by]

    rows = (
        await session.execute(
            select(
                col.label("g"),
                func.count().label("calls"),
                func.coalesce(func.sum(LlmUsage.prompt_tokens), 0).label("pt"),
                func.coalesce(func.sum(LlmUsage.completion_tokens), 0).label("ct"),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0).label("tt"),
                func.sum(func.cast(LlmUsage.estimated, Integer)).label("est"),
            )
            .where(LlmUsage.created_at >= since)
            .group_by(col)
            .order_by(func.sum(LlmUsage.total_tokens).desc())
        )
    ).all()

    items = [
        {
            "group": r.g or "(空)",
            "calls": int(r.calls),
            "prompt_tokens": int(r.pt),
            "completion_tokens": int(r.ct),
            "total_tokens": int(r.tt),
            "estimated_calls": int(r.est or 0),
        }
        for r in rows
    ]
    total = sum(i["total_tokens"] for i in items)
    return {
        "days": days,
        "group_by": group_by,
        "total_tokens": total,
        "total_calls": sum(i["calls"] for i in items),
        "items": items,
    }


async def _overview(session: AsyncSession, days: int, user_id: str | None) -> dict:
    """聚合出看板需要的四组数据：按天、按模型、按客户端、按来源。"""
    since = datetime.now(UTC) - timedelta(days=days)
    base = [LlmUsage.created_at >= since]
    if user_id:
        base.append(LlmUsage.user_id == user_id)

    day_col = func.date(LlmUsage.created_at)

    async def grouped(col, order_by_tokens: bool = True):
        stmt = (
            select(
                col.label("g"),
                func.count().label("calls"),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0).label("tokens"),
            )
            .where(*base)
            .group_by(col)
        )
        stmt = stmt.order_by(func.sum(LlmUsage.total_tokens).desc()) if order_by_tokens else stmt.order_by(col)
        rows = (await session.execute(stmt)).all()
        return [
            {"group": str(r.g) if r.g is not None else "(空)", "calls": int(r.calls), "tokens": int(r.tokens)}
            for r in rows
        ]

    by_day = await grouped(day_col, order_by_tokens=False)
    by_model = await grouped(LlmUsage.model_id)

    async def grouped_key() -> list[dict]:
        """按虚拟 Key 聚合，并带出 Key 的名字。

        为什么需要：Dify / Claude Code / Cursor 这些外部接入的 UA 都是
        python-httpx 或 openai-sdk，client 维度分不开；真正能区分接入方的是 Key。
        """
        stmt = (
            select(
                ApiKey.name.label("name"),
                LlmUsage.key_id.label("kid"),
                func.count().label("calls"),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0).label("tt"),
            )
            .join(ApiKey, ApiKey.id == LlmUsage.key_id)
            .where(LlmUsage.created_at >= since)
            .group_by(ApiKey.name, LlmUsage.key_id)
            .order_by(func.sum(LlmUsage.total_tokens).desc())
        )
        rows = (await session.execute(stmt)).all()
        return [
            {"name": r.name or "(未命名)", "key_id": r.kid, "calls": int(r.calls), "total_tokens": int(r.tt)}
            for r in rows
        ]

    by_client = await grouped(LlmUsage.client)
    for item in by_client:
        item["label"] = client_label(item.get("group", ""))
    by_source = await grouped(LlmUsage.source)

    totals = (
        await session.execute(
            select(
                func.count(),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                func.coalesce(func.sum(LlmUsage.prompt_tokens), 0),
                func.coalesce(func.sum(LlmUsage.completion_tokens), 0),
                func.sum(func.cast(LlmUsage.estimated, Integer)),
            ).where(*base)
        )
    ).one()

    out = {
        "days": days,
        "scope": "me" if user_id else "all",
        "total_calls": int(totals[0] or 0),
        "total_tokens": int(totals[1] or 0),
        "prompt_tokens": int(totals[2] or 0),
        "completion_tokens": int(totals[3] or 0),
        "estimated_calls": int(totals[4] or 0),
        "by_day": by_day,
        "by_model": by_model,
        "by_client": by_client,
        "by_key": await grouped_key(),
        "by_source": by_source,
    }
    if not user_id:
        out["by_user"] = await grouped(LlmUsage.user_id)
    return out


@router.get("/v1/usage/me")
async def my_usage(
    request: Request,
    days: int = Query(default=30, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    """员工看自己的用量。不需要额外权限 —— 看自己的数据是基本权利。"""
    return await _overview(session, days, identity.user_id)


@router.get("/v1/admin/usage/overview")
async def admin_usage(
    request: Request,
    days: int = Query(default=30, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:read")),
) -> dict:
    """管理员看全员用量（含按人排行）。"""
    return await _overview(session, days, None)


@router.get("/v1/admin/usage/recent")
async def usage_recent(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    source: str = "",
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:read")),
) -> dict:
    stmt = select(LlmUsage).order_by(LlmUsage.id.desc()).limit(limit)
    if source:
        stmt = stmt.where(LlmUsage.source == source)
    rows = (await session.execute(stmt)).scalars().all()
    return {
        "count": len(rows),
        "items": [
            {
                "id": r.id,
                "at": r.created_at.isoformat() if r.created_at else None,
                "source": r.source,
                "entry": r.entry,
                "user_id": r.user_id,
                "key_prefix": r.key_prefix,
                "client": r.client,
                "model_id": r.model_id,
                "tokens": r.total_tokens,
                "estimated": r.estimated,
                "latency_ms": r.latency_ms,
                "status": r.status,
            }
            for r in rows
        ],
    }
