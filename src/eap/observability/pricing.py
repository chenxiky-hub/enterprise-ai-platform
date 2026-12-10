"""金额结算：把 token 换算成钱，并把"当时的单价"钉进账单。

两条原则（与证据链/审计同一套）：

1. **按当时单价结算**：价格表带 `effective_from`，计量写入时取
   "最近一条已生效"的价格。之后改价，历史账单不变——账单是事实，不是视图。
2. **没配价就是 0，不猜**：绝不拿别的模型的价、也不拿"行业均价"顶上去。
   宁可显示"未配价"，也不要一个看起来合理的错数字。

单位：价格表按"元/百万 token"存，计量按实际 token 折算。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import ModelPrice

log = logging.getLogger(__name__)


async def resolve_price(session: AsyncSession, *, model_id: str, at: datetime | None = None) -> ModelPrice | None:
    """取该模型在 `at` 时刻生效的单价（最近一条 effective_from <= at）。"""
    moment = at or datetime.now(UTC)
    rows = (
        (
            await session.execute(
                select(ModelPrice)
                .where(ModelPrice.model_id == model_id, ModelPrice.effective_from <= moment)
                .order_by(ModelPrice.effective_from.desc())
                .limit(1)
            )
        )
        .scalars()
        .all()
    )
    return rows[0] if rows else None


def compute_cost(
    price: ModelPrice | None, *, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0
) -> tuple[float, str]:
    """返回 (金额, 价格行 ID)。未配价 → (0.0, "")。

    输入按"缓存命中 / 未命中"两档拆开（TD-013 的补齐）：
      * 价格行配了 input_cache_per_mtok：命中部分用缓存价，其余按输入价；
      * 没配（=0）：全部按输入单价兜底——不猜折扣，账单宁可偏高不编数。
    """
    if price is None:
        return 0.0, ""
    cached = min(max(cached_tokens, 0), max(prompt_tokens, 0))
    uncached = max(prompt_tokens - cached, 0)
    cache_rate = float(price.input_cache_per_mtok or 0.0) or float(price.input_per_mtok)
    cost = (
        (cached / 1_000_000) * cache_rate
        + (uncached / 1_000_000) * float(price.input_per_mtok)
        + (completion_tokens / 1_000_000) * float(price.output_per_mtok)
    )
    return round(cost, 6), price.id


async def settle(
    session: AsyncSession, *, model_id: str, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0
) -> dict[str, Any]:
    """结算一次调用的金额（供计量写入前调用）。"""
    try:
        price = await resolve_price(session, model_id=model_id)
    except Exception as exc:
        log.warning("读取模型单价失败（本次金额记 0）：%s", exc)
        return {"cost": 0.0, "price_id": "", "priced": False}
    cost, price_id = compute_cost(
        price, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, cached_tokens=cached_tokens
    )
    return {"cost": cost, "price_id": price_id, "priced": price is not None}
