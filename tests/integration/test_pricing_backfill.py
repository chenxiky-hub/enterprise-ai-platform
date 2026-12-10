"""定价与成本补算。

钉住四条不变量：

1. **0 元价格必须被拒绝**：一条 0/0 记录曾把 519 笔历史成本算成 0，
   账单看起来"几乎没花钱"——这比不加价格更危险，因为它伪装成正常结算。
2. **同一模型同一生效时刻只能有一条价格**：两条同刻记录时"取最近一条"是不确定的，
   同一笔调用可能两次算出不同金额。
3. **补算只动 price_id 为空的行**：已结算的金额是历史事实，重算等于篡改账单。
4. **补算必须留标记**：账单要能区分"原始结算"与"事后估算"。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import IntegrityError

from eap.db import Base, build_engine
from eap.db.models import (
    LlmUsage,
    ModelEntry,
    ModelPrice,
    ModelVendor,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from eap.observability.pricing import compute_cost, resolve_price
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings

ADMIN = "u_price_admin"


def _hdr(uid: str) -> dict:
    return {"x-eap-user-id": uid}


@pytest.fixture()
async def env(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    settings = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'price.db'}"})
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, expire_on_commit=False)

    async with sm() as s:
        codes = [("admin:model:read", "看价格"), ("admin:model:write", "改价格"), ("admin:usage:read", "看用量")]
        s.add_all([Permission(id=c, code=c, description=d) for c, d in codes])
        s.add_all(
            [
                Role(id="r_price", code="price_admin", name="定价管理员"),
                User(
                    id=ADMIN,
                    username="price_admin",
                    display_name="管理员",
                    status="active",
                    user_type="local",
                    department="IT中心",
                ),
            ]
        )
        await s.flush()
        s.add_all(
            [RolePermission(role_id="r_price", permission_code=c) for c, _ in codes]
            + [UserRole(user_id=ADMIN, role_id="r_price")]
        )
        s.add_all([ModelVendor(id="v1", name="deepseek", base_url="https://api.deepseek.com/v1")])
        await s.flush()
        s.add(ModelEntry(id="deepseek-chat", vendor_id="v1", model_name="deepseek-chat", label="V3"))
        await s.commit()

    app = create_app(settings)
    app.state.sessionmaker = sm
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield {"client": c, "sm": sm, "settings": settings}
    await engine.dispose()


async def test_zero_price_rejected(env) -> None:
    r = await env["client"].post(
        "/v1/admin/model-prices",
        headers=_hdr(ADMIN),
        json={"model_id": "deepseek-chat", "input_per_mtok": 0, "output_per_mtok": 0},
    )
    assert r.status_code == 400
    assert "同时为 0" in r.text


async def test_price_created_and_resolved(env) -> None:
    r = await env["client"].post(
        "/v1/admin/model-prices",
        headers=_hdr(ADMIN),
        json={"model_id": "deepseek-chat", "input_per_mtok": 2, "output_per_mtok": 8, "note": "官网"},
    )
    assert r.status_code == 200

    from sqlalchemy.ext.asyncio import async_sessionmaker

    engine = build_engine(env["settings"])
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        price = await resolve_price(s, model_id="deepseek-chat")
        assert price is not None
        cost, price_id = compute_cost(price, prompt_tokens=1_000_000, completion_tokens=0)
        assert cost == pytest.approx(2.0)
        assert price_id == price.id
    await engine.dispose()


async def test_duplicate_effective_from_conflicts(env) -> None:
    """同一模型同一生效时刻不允许两条：否则"取最近一条"结果不确定。"""
    from datetime import UTC, datetime

    from sqlalchemy.ext.asyncio import async_sessionmaker

    engine = build_engine(env["settings"])
    sm = async_sessionmaker(engine, expire_on_commit=False)
    moment = datetime(2026, 11, 1, tzinfo=UTC)
    async with sm() as s:
        s.add(
            ModelPrice(id="mp_a", model_id="deepseek-chat", input_per_mtok=2, output_per_mtok=8, effective_from=moment)
        )
        await s.commit()
        s.add(
            ModelPrice(id="mp_b", model_id="deepseek-chat", input_per_mtok=3, output_per_mtok=9, effective_from=moment)
        )
        with pytest.raises(IntegrityError):
            await s.commit()
    await engine.dispose()


async def test_backfilled_rows_are_visible(env) -> None:
    """补算过的行要在部门分摊里单独计数，账单能区分"原始结算"与"事后估算"。"""
    from datetime import UTC, datetime

    from sqlalchemy.ext.asyncio import async_sessionmaker

    engine = build_engine(env["settings"])
    sm = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)
    async with sm() as s:
        s.add_all(
            [
                LlmUsage(trace_id="b1", user_id=ADMIN, total_tokens=1000, cost=0.5, created_at=now),
                LlmUsage(trace_id="b2", user_id=ADMIN, total_tokens=1000, cost=0.25, created_at=now, backfilled_at=now),
            ]
        )
        await s.commit()
    await engine.dispose()

    r = await env["client"].get(
        "/v1/admin/usage/by-department", headers=_hdr(ADMIN), params={"days": 7, "basis": "user"}
    )
    body = r.json()
    assert body["backfilled_calls"] == 1
    assert "估算" in body["backfilled_hint"]
    assert body["total_cost"] == 0.75
