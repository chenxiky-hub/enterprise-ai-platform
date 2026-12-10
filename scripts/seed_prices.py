"""把已知模型单价种进价格表（幂等：已有当前价的模型跳过）。

为什么单独一个脚本而不是写死在迁移里：
    价格是**外部事实**，会变。写进迁移等于把某一天的报价永久钉进代码，
    以后改价要发版；而价格表本身支持 effective_from 分段，改价是运营动作。

口径（重要，别当成精确账单）：
    DeepSeek 自 2026-08-17 起实行**峰谷定价**，且输入分"缓存命中/未命中"两档。
    平台价格表已有"输入/输出/缓存命中输入"三档单价，但**峰谷时段仍无法表达**（TD-013），
    取 **高峰价**，即上限口径：账单会偏高（不会偏低），适合做预算约束。
    缓存命中价按 v3 系官网比例（命中 = 未命中输入 × 1/4）推算，改价请走价格表。
    来源：https://api-docs.deepseek.com/zh-cn/quick_start/pricing

用法：
    python scripts/seed_prices.py                # 只补缺价的模型（默认 dry-run）
    python scripts/seed_prices.py --apply        # 真正写库
    python scripts/seed_prices.py --apply --model deepseek-chat --in 3 --out 9 --cache 0.75
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from datetime import UTC, datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from sqlalchemy import select

from eap.db.base import build_engine, build_sessionmaker
from eap.db.models import ModelEntry, ModelPrice, ModelVendor
from eap.settings import get_settings

SOURCE = "DeepSeek 官网 2026-08-17 峰谷价（取高峰，缓存命中按未命中输入×1/4 推算）"

# model_id -> (输入 元/百万, 输出 元/百万, 缓存命中输入 元/百万, 备注)
PRICE_BOOK: dict[str, tuple[float, float, float, str]] = {
    "deepseek-chat": (3.0, 9.0, 0.75, f"{SOURCE}；deepseek-chat 对应 v4-flash 非思考模式"),
    "deepseek-reasoner": (3.0, 9.0, 0.75, f"{SOURCE}；deepseek-reasoner 对应 v4-flash 思考模式"),
    "deepseek-v4-flash": (3.0, 9.0, 0.75, SOURCE),
    "deepseek-v4-pro": (9.0, 27.0, 2.25, f"{SOURCE}；v4-pro 高峰口径"),
}


async def main(apply: bool, only_model: str, in_price: float, out_price: float, cache_price: float) -> int:
    settings = get_settings()
    engine = build_engine(settings)
    sm = build_sessionmaker(engine)
    now = datetime.now(UTC)

    async with sm() as s:
        entries = {e.id: e for e in (await s.execute(select(ModelEntry))).scalars().all()}
        vendor_names = {v.id: v.name for v in (await s.execute(select(ModelVendor))).scalars().all()}
        rows = (await s.execute(select(ModelPrice))).scalars().all()
        priced = {p.model_id for p in rows}

        # 价格表已从"输入/输出"两档升级为三档（含缓存命中输入价）。
        # 旧价格行 input_cache_per_mtok=0 时计价按输入单价兜底（上限口径，不会算错方向），
        # 但既然官方分了两档，旧行能补就补——补的是精确度，不是方向。
        patched = 0
        for p in rows:
            book_row = PRICE_BOOK.get(p.model_id)
            if book_row and float(p.input_cache_per_mtok or 0) == 0:
                p.input_cache_per_mtok = book_row[2]
                patched += 1
        if patched:
            print(f"{'补写' if apply else '待补'} {patched} 条旧价格行的缓存命中单价")

        if only_model:
            book = {only_model: (in_price, out_price, cache_price, "手工指定")}
        else:
            book = PRICE_BOOK

        plan: list[tuple[str, float, float, float, str, str]] = []
        for mid, (pin, pout, pcache, note) in book.items():
            if mid in priced:
                continue
            if entries and mid not in entries:
                # 目录里没有这个模型：照种不误（可能是历史用量的模型），但提示一声
                print(f"提示 {mid}：模型目录里没有，仍按历史用量归因写入")
            vendor = ""
            if mid in entries:
                vendor = vendor_names.get(entries[mid].vendor_id, "")
            plan.append((mid, pin, pout, pcache, note, vendor))

        if not plan and not patched:
            print("没有需要补价的模型")
            return 0

        total = 0
        for mid, pin, pout, pcache, note, vendor in plan:
            print(
                f"{'写入' if apply else '待写'} {mid}: 输入 {pin} / 缓存命中 {pcache} / 输出 {pout} "
                f"元每百万 token（{note[:36]}…）"
            )
            if not apply:
                continue
            s.add(
                ModelPrice(
                    id=f"mp_{uuid.uuid4().hex[:16]}",
                    model_id=mid,
                    vendor=vendor,
                    input_per_mtok=pin,
                    output_per_mtok=pout,
                    input_cache_per_mtok=pcache,
                    currency="CNY",
                    effective_from=now,
                    note=note[:200],
                    created_by="script:seed_prices",
                )
            )
            total += 1
        if apply:
            await s.commit()
            print(f"已写入 {total} 条价格；补写缓存价 {patched} 条")
            print("下一步：python scripts/backfill_cost.py --apply   # 给历史未配价的用量补算成本（会标记为补算）")
        else:
            print("dry-run：加 --apply 才写库")
    await engine.dispose()
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="种入已知模型单价")
    ap.add_argument("--apply", action="store_true", help="真正写库（默认只打印计划）")
    ap.add_argument("--model", default="", help="只处理指定模型")
    ap.add_argument("--in", dest="in_price", type=float, default=0.0, help="输入单价（元/百万 token）")
    ap.add_argument("--out", dest="out_price", type=float, default=0.0, help="输出单价（元/百万 token）")
    ap.add_argument("--cache", dest="cache_price", type=float, default=0.0, help="缓存命中输入单价（元/百万 token）")
    a = ap.parse_args()
    if a.model and a.in_price <= 0 and a.out_price <= 0:
        print("指定 --model 时必须给 --in / --out")
        sys.exit(2)
    sys.exit(asyncio.run(main(a.apply, a.model, a.in_price, a.out_price, a.cache_price)))
