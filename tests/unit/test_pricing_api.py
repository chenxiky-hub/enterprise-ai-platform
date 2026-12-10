"""价格表读取：空表和有数据都要正确。

这个测试是补出来的——上一版只验证了"空表返回 200"，
一旦有价格行就 500（ModelEntry 的字段名写错）。空列表里循环不执行，
所以缺陷被"看起来正常"掩盖了。**有数据才算测过。**
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from eap.db.models import Base, ModelEntry, ModelPrice
from eap.platform_gateway.pricing_api import list_prices


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        yield s
    await engine.dispose()


@pytest.fixture
def admin():
    class _Id:
        user_id = "u_admin"
        roles = ["platform_admin"]
        permissions = {"*"}

    return _Id()


@pytest.mark.asyncio
async def test_list_prices_with_rows(session, admin):
    session.add(
        ModelEntry(
            id="GLM-5.3",
            vendor_id="zhipu",
            model_name="glm-5.3",
            label="GLM-5.3",
            aliases=[],
        )
    )
    session.add(
        ModelPrice(
            id="mp_1",
            model_id="GLM-5.3",
            vendor="zhipu",
            input_per_mtok=2.0,
            output_per_mtok=8.0,
            effective_from=datetime.now(UTC),
        )
    )
    await session.commit()

    out = await list_prices(identity=admin, session=session)
    assert out["count"] == 1
    item = out["items"][0]
    assert item["model_id"] == "GLM-5.3"
    assert item["display_name"] == "GLM-5.3"   # 有数据时才暴露的字段名问题
    assert item["input_per_mtok"] == 2.0
    assert out["unpriced_models"] == []


@pytest.mark.asyncio
async def test_list_prices_empty(session, admin):
    out = await list_prices(identity=admin, session=session)
    assert out["count"] == 0
    assert out["items"] == []
