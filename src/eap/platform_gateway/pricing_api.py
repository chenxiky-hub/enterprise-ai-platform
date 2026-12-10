"""单价与金额归因接口。

三个数字的用途（缺一个都答不了"值不值"）：

```
总成本            花了多少钱
单位成本          一次成功任务多少钱   ← 老板唯一关心的
未配价调用数      有多少笔没算钱（否则总成本是假的）
```

**未配价必须显式可见**：配了 3 个模型里只有 1 个有价，总成本会低得离谱，
如果不报"未配价调用数"，看板上就会出现一个"看起来在省钱"的假象。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import LlmUsage, Message, ModelEntry, ModelPrice, ModelVendor, Run
from eap.errors import Conflict, InvalidRequest
from eap.security.deps import Identity
from eap.security.rbac import require_permission

router = APIRouter(prefix="/v1", tags=["pricing"])

SessionDep = Depends(get_session)
AdminRead = Depends(require_permission("admin:model:read"))
AdminWrite = Depends(require_permission("admin:model:write"))


class PriceIn(BaseModel):
    model_config = {"extra": "forbid"}

    model_id: str = Field(min_length=1, max_length=64)
    input_per_mtok: float = Field(ge=0, description="输入单价：元/百万 token")
    output_per_mtok: float = Field(ge=0, description="输出单价：元/百万 token")
    input_cache_per_mtok: float = Field(
        0, ge=0, description="缓存命中输入单价：元/百万 token；0=未配置（按输入价结算）"
    )
    currency: str = Field("CNY", max_length=8)
    note: str = Field("", max_length=200, description="价格来源（官网链接/报价单号）")


@router.get("/admin/model-prices")
async def list_prices(
    identity: Identity = AdminRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """返回每个模型的当前生效价 + 历史条数。"""
    rows = (await session.execute(select(ModelPrice).order_by(ModelPrice.effective_from.desc()))).scalars().all()
    models = {m.id: m for m in (await session.execute(select(ModelEntry))).scalars().all()}

    def _label(mid: str) -> str:
        """展示名：ModelEntry 用的是 label，不是 display_name（这里踩过 500）。"""
        m = models.get(mid)
        return getattr(m, "label", "") or mid

    vendors = {v.id: v.name for v in (await session.execute(select(ModelVendor))).scalars().all()}

    def _vendor(mid: str) -> str:
        m = models.get(mid)
        vid = getattr(m, "vendor_id", "") or ""
        return vendors.get(vid, vid)  # vendor_id 是 mv_xxx，给人看要换成名字

    current: dict[str, ModelPrice] = {}
    history: dict[str, int] = {}
    for r in rows:
        history[r.model_id] = history.get(r.model_id, 0) + 1
        current.setdefault(r.model_id, r)  # rows 已按生效时间倒序
    items = [
        {
            "model_id": mid,
            "display_name": _label(mid),
            "vendor": p.vendor or _vendor(mid),
            "input_per_mtok": p.input_per_mtok,
            "output_per_mtok": p.output_per_mtok,
            "input_cache_per_mtok": p.input_cache_per_mtok,
            "currency": p.currency,
            "effective_from": p.effective_from.isoformat() if p.effective_from else "",
            "note": p.note,
            "history_count": history.get(mid, 0),
        }
        for mid, p in current.items()
    ]
    unpriced = [m.id for m in models.values() if m.id not in current]
    return {"count": len(items), "items": items, "unpriced_models": unpriced}


@router.post("/admin/model-prices")
async def add_price(
    body: PriceIn,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """新增一条价格（从现在起生效）。历史账单不受影响。"""
    # 0 元价格曾经真实发生过：一条 0/0 记录把 519 笔历史成本算成了 0，
    # 账单看起来"几乎没花钱"。真正的免费模型不需要价格行（没有价格 = 未定价）。
    if body.input_per_mtok <= 0 and body.output_per_mtok <= 0:
        raise InvalidRequest(
            "输入和输出单价不能同时为 0：这会把成本算成 0 但看起来像正常结算。"
            "确实免费的模型请不要建价格行（无价格即未定价，账单会标为未定价）。"
        )

    row = ModelPrice(
        id=f"mp_{uuid.uuid4().hex[:16]}",
        model_id=body.model_id,
        vendor="",
        input_per_mtok=body.input_per_mtok,
        output_per_mtok=body.output_per_mtok,
        input_cache_per_mtok=body.input_cache_per_mtok,
        currency=body.currency,
        effective_from=datetime.now(UTC),
        note=body.note,
        created_by=identity.user_id,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        # 同一 (模型, 生效时刻) 已存在：两条同刻记录会让"取最近一条"变成不确定行为
        raise Conflict(
            "该模型在这个生效时刻已有价格记录，请改生效时间或直接改现有记录",
            details={"reason": str(exc.orig)[:120]},
        ) from exc
    return {"ok": True, "id": row.id, "note": "已生效；历史账单一律按当时单价，不随本次改价变化"}


@router.get("/admin/usage/cost")
async def cost_summary(
    days: int = 30,
    identity: Identity = AdminRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """金额归因：总成本 / 单位成本 / 未配价笔数 / 按入口与模型拆分。"""
    since = datetime.now(UTC) - timedelta(days=max(1, min(days, 365)))
    where = LlmUsage.created_at >= since

    total_cost = float((await session.execute(select(func.sum(LlmUsage.cost)).where(where))).scalar() or 0)
    total_calls = int((await session.execute(select(func.count()).select_from(LlmUsage).where(where))).scalar() or 0)
    total_tokens = int((await session.execute(select(func.sum(LlmUsage.total_tokens)).where(where))).scalar() or 0)
    unpriced = int(
        (
            await session.execute(select(func.count()).select_from(LlmUsage).where(where, LlmUsage.price_id == ""))
        ).scalar()
        or 0
    )

    by_entry = (
        await session.execute(
            select(LlmUsage.entry, func.count().label("calls"), func.sum(LlmUsage.cost).label("cost"))
            .where(where)
            .group_by(LlmUsage.entry)
            .order_by(func.sum(LlmUsage.cost).desc())
            .limit(10)
        )
    ).all()
    by_model = (
        await session.execute(
            select(LlmUsage.model_id, func.count().label("calls"), func.sum(LlmUsage.cost).label("cost"))
            .where(where)
            .group_by(LlmUsage.model_id)
            .order_by(func.sum(LlmUsage.cost).desc())
            .limit(10)
        )
    ).all()
    by_user = (
        await session.execute(
            select(LlmUsage.user_id, func.count().label("calls"), func.sum(LlmUsage.cost).label("cost"))
            .where(where)
            .group_by(LlmUsage.user_id)
            .order_by(func.sum(LlmUsage.cost).desc())
            .limit(10)
        )
    ).all()

    # 单位成本：分母用"成功任务数"，没有任务时退回"助手回复条数"
    succeeded_runs = int(
        (
            await session.execute(select(func.count()).select_from(Run).where(Run.status.in_(("done", "succeeded"))))
        ).scalar()
        or 0
    )
    assistant_msgs = int(
        (await session.execute(select(func.count()).select_from(Message).where(Message.role == "assistant"))).scalar()
        or 0
    )

    return {
        "days": days,
        "total_cost": round(total_cost, 4),
        "total_calls": total_calls,
        "total_tokens": total_tokens,
        "unpriced_calls": unpriced,
        "priced_ratio": round((total_calls - unpriced) / total_calls, 4) if total_calls else 0.0,
        "successful_runs": succeeded_runs,
        "cost_per_successful_run": round(total_cost / succeeded_runs, 4) if succeeded_runs else 0.0,
        "assistant_messages": assistant_msgs,
        "cost_per_message": round(total_cost / assistant_msgs, 6) if assistant_msgs else 0.0,
        "by_entry": [{"entry": e, "calls": int(c), "cost": round(float(cost or 0), 4)} for e, c, cost in by_entry],
        "by_model": [{"model": m, "calls": int(c), "cost": round(float(cost or 0), 4)} for m, c, cost in by_model],
        "by_user": [{"user": u, "calls": int(c), "cost": round(float(cost or 0), 4)} for u, c, cost in by_user],
    }
