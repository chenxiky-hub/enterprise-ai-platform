"""金额结算：按当时单价、没配价就是 0、改价不影响历史。

这三条是账单可信的前提。少任何一条，成本看板就会给出一个"看起来合理"的错数字。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from eap.db.models import Base, ModelPrice
from eap.observability.pricing import compute_cost, resolve_price, settle


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        yield s
    await engine.dispose()


async def _price(session, model="glm-4", inp=1.0, out=2.0, at=None, pid="mp1"):
    row = ModelPrice(
        id=pid,
        model_id=model,
        input_per_mtok=inp,
        output_per_mtok=out,
        effective_from=at or datetime.now(UTC),
    )
    session.add(row)
    await session.commit()
    return row


@pytest.mark.asyncio
async def test_resolve_picks_latest_effective(session):
    now = datetime.now(UTC)
    await _price(session, inp=1.0, at=now - timedelta(days=30), pid="old")
    await _price(session, inp=3.0, at=now - timedelta(days=1), pid="new")

    p = await resolve_price(session, model_id="glm-4")
    assert p is not None and p.id == "new", "必须取最近一条已生效的价格"


@pytest.mark.asyncio
async def test_resolve_ignores_future_price(session):
    now = datetime.now(UTC)
    await _price(session, inp=1.0, at=now - timedelta(days=10), pid="current")
    await _price(session, inp=99.0, at=now + timedelta(days=1), pid="future")

    p = await resolve_price(session, model_id="glm-4")
    assert p is not None and p.id == "current", "未来生效的价格不能提前用"


@pytest.mark.asyncio
async def test_history_not_affected_by_price_change(session):
    """改价之后，按旧时间点结算仍用旧价。"""
    now = datetime.now(UTC)
    await _price(session, inp=1.0, out=1.0, at=now - timedelta(days=10), pid="v1")
    await _price(session, inp=10.0, out=10.0, at=now, pid="v2")

    old = await resolve_price(session, model_id="glm-4", at=now - timedelta(days=5))
    assert old is not None and old.id == "v1"
    cost_old, _ = compute_cost(old, prompt_tokens=1_000_000, completion_tokens=0)
    assert cost_old == pytest.approx(1.0)


def test_compute_cost_per_mtok():
    p = ModelPrice(id="x", model_id="m", input_per_mtok=2.0, output_per_mtok=8.0)
    cost, _ = compute_cost(p, prompt_tokens=500_000, completion_tokens=250_000)
    assert cost == pytest.approx(1.0 + 2.0)


def test_compute_cost_cache_tier():
    """配了缓存命中价：命中部分按缓存价，其余按输入价（TD-013 补齐）。"""
    p = ModelPrice(id="x", model_id="m", input_per_mtok=4.0, output_per_mtok=0.0, input_cache_per_mtok=1.0)
    # 1M 输入其中 0.75M 命中：0.75×1 + 0.25×4 = 1.75（不配缓存档则是 4.0）
    cost, _ = compute_cost(p, prompt_tokens=1_000_000, completion_tokens=0, cached_tokens=750_000)
    assert cost == pytest.approx(1.75)


def test_compute_cost_cache_not_configured_falls_back_to_input():
    """没配缓存价（=0）：全部按输入单价兜底，不猜折扣。"""
    p = ModelPrice(id="x", model_id="m", input_per_mtok=4.0, output_per_mtok=0.0, input_cache_per_mtok=0.0)
    cost, _ = compute_cost(p, prompt_tokens=1_000_000, completion_tokens=0, cached_tokens=750_000)
    assert cost == pytest.approx(4.0)


def test_compute_cost_cached_exceeds_prompt_clamped():
    """命中数超过输入数（上游口径异常）：压回输入数，不能算出负数输入。"""
    p = ModelPrice(id="x", model_id="m", input_per_mtok=4.0, output_per_mtok=0.0, input_cache_per_mtok=1.0)
    cost, _ = compute_cost(p, prompt_tokens=100_000, completion_tokens=0, cached_tokens=500_000)
    assert cost == pytest.approx(0.1)


@pytest.mark.asyncio
async def test_unpriced_returns_zero_not_guess(session):
    """没配价 → 0，绝不猜一个"行业均价"。"""
    out = await settle(session, model_id="unpriced-model", prompt_tokens=1000, completion_tokens=500)
    assert out["priced"] is False
    assert out["cost"] == 0.0
    assert out["price_id"] == ""
