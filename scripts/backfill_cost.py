"""按"当时的生效价"补算历史用量成本。

为什么需要它（实测出来的问题）：
    535 条用量里有 519 条成本为 0，price_id 为空——
    因为这些行写于价格表建立之前。它们不是"免费"，是"当时算不出来"。
    结果：账单显示几乎没花钱，而实际烧了 8800 万 token。

四种计费口径（务必区分，别把估算当结算）：

    当时生效价   usage.created_at 之前最近一条价格     ← 最准，但早期数据没有
    最早已知价   该模型最早的一条价格（视为当时也是这个价）← 估算，必须显式标注
    无价可查     该模型整个价格表都没有记录             ← 保持 0，并在报告里点出来

三条原则（改脚本前先读）：

1. **只补 price_id 为空的行**：已有结算值的行一律不动。
   "写入时结算"是既有事实，改它就等于篡改历史账单。
2. **必须标记**：补算过的行写 backfilled_at，账单页能区分"原始结算"与"事后补算"。
3. **默认 dry-run**：先看差多少钱，再决定写不写。真金白银的动作不该静默执行。

用法：
    python scripts/backfill_cost.py                # 只算不改（默认）
    python scripts/backfill_cost.py --apply        # 真正写库
    python scripts/backfill_cost.py --days 30      # 只补最近 30 天
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from sqlalchemy import select

from eap.db.base import build_engine, build_sessionmaker
from eap.db.models import LlmUsage, ModelPrice
from eap.observability.pricing import compute_cost, resolve_price
from eap.settings import get_settings


async def _earliest_price(session, model_id: str) -> ModelPrice | None:
    """该模型最早的一条价格：用于给"写于配价之前"的历史记录做估算。"""
    rows = (
        (
            await session.execute(
                select(ModelPrice)
                .where(ModelPrice.model_id == model_id)
                .order_by(ModelPrice.effective_from.asc())
                .limit(1)
            )
        )
        .scalars()
        .all()
    )
    return rows[0] if rows else None


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写库（默认只演算）")
    ap.add_argument("--days", type=int, default=0, help="只补最近 N 天（0=全部）")
    ap.add_argument(
        "--no-fallback",
        action="store_true",
        help="不使用最早已知价估算（默认使用：早期数据写于配价之前，只有估算才能让账单接近真实）",
    )
    args = ap.parse_args()

    eng = build_engine(get_settings())
    sm = build_sessionmaker(eng)
    total_delta = 0.0
    filled = 0
    estimated = 0
    still_unpriced = 0
    by_model: dict[str, list[float]] = {}

    async with sm() as s:
        stmt = select(LlmUsage).where(LlmUsage.price_id == "", LlmUsage.total_tokens > 0)
        if args.days > 0:
            stmt = stmt.where(LlmUsage.created_at >= datetime.now(UTC) - timedelta(days=args.days))
        rows = (await s.execute(stmt.order_by(LlmUsage.created_at))).scalars().all()
        print(f"待补算 {len(rows)} 条（price_id 为空且 tokens>0）")

        # 同一 (模型, 天) 的价格只查一次：519 条逐条查库没必要
        cache: dict[tuple[str, str], object] = {}
        for r in rows:
            key = (r.model_id, r.created_at.strftime("%Y-%m-%d"))
            if key not in cache:
                price = await resolve_price(s, model_id=r.model_id, at=r.created_at)
                if price is None and not args.no_fallback:
                    # 当时没有价格：退到该模型最早的一条，并记为"估算"
                    price = await _earliest_price(s, r.model_id)
                cache[key] = price
            price = cache[key]
            if price is None:
                still_unpriced += 1
                continue
            if price.effective_from and price.effective_from > r.created_at:
                estimated += 1
            cost, price_id = compute_cost(
                price, prompt_tokens=r.prompt_tokens or 0, completion_tokens=r.completion_tokens or 0
            )
            delta = round(cost - (r.cost or 0.0), 6)
            total_delta += delta
            filled += 1
            slot = by_model.setdefault(r.model_id, [0, 0.0, 0.0])
            slot[0] += 1
            slot[1] += r.total_tokens or 0
            slot[2] += cost
            if args.apply and delta != 0:
                r.cost = cost
                r.price_id = price_id
                r.backfilled_at = datetime.now(UTC)

        if args.apply:
            await s.commit()

    await eng.dispose()

    print(f"\n{'模型':22}{'笔数':>8}{'tokens':>14}{'补算金额(元)':>16}")
    for mid, (n, tokens, cost) in sorted(by_model.items(), key=lambda x: -x[1][2]):
        print(f"{mid:22}{n:>8}{tokens:>14,}{cost:>16.4f}")
    note = f"（其中 {estimated} 笔当时无价、按最早已知价估算）" if estimated else ""
    print(f"\n合计：补算 {filled} 笔{note}，金额 {total_delta:.4f} 元；仍无价可查 {still_unpriced} 笔")
    if not args.apply:
        print("\n这是演算结果，未写库。确认无误后加 --apply 执行。")
    else:
        print("\n已写库。补算过的行 backfilled_at 已标记，可与原始结算值区分。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
