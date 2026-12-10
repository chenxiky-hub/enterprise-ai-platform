"""应用维度治理（B 路线）：注册表 + 密钥归因 + 按应用配额。

钉住五条不变量（每条都是"不成立就等于没做"）：

1. **code 唯一且不可变**：日志/账单/监控按它聚合，改名会让历史对不上
2. **只有应用负责人或管理员能为其签发 key**：否则谁都能把账单挂到别人部门
3. **停用的应用不能签发新 key**，但历史用量保留（事实不能被删）
4. **配额按 app 独立计算**：别的应用烧爆不该影响它，反之亦然
5. **未归因调用不伪造 app**：平台内对话 app_id 为空，账单显示"平台内对话"
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine
from eap.db.models import ApiKey, App, LlmUsage, Permission, QuotaRule, Role, RolePermission, User, UserRole
from eap.platform_gateway.app import create_app
from eap.quotas.service import check, used_tokens
from tests.conftest import make_settings

ADMIN = "u_app_admin"
OWNER = "u_app_owner"
OTHER = "u_app_other"


def _hdr(uid: str) -> dict:
    return {"x-eap-user-id": uid}


@pytest.fixture()
async def env(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    settings = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'apps.db'}"})
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, expire_on_commit=False)

    async with sm() as s:
        codes = [
            ("admin:app:read", "查应用"),
            ("admin:app:write", "管应用"),
            ("admin:usage:read", "看用量"),
        ]
        s.add_all([Permission(id=c, code=c, description=d) for c, d in codes])
        s.add_all(
            [
                Role(id="r_app_admin", code="app_admin", name="应用管理员"),
                User(id=ADMIN, username="app_admin", display_name="管理员", status="active", user_type="local"),
                User(id=OWNER, username="app_owner", display_name="负责人", status="active", user_type="local"),
                User(id=OTHER, username="app_other", display_name="别人", status="active", user_type="local"),
            ]
        )
        await s.flush()
        s.add_all(
            [RolePermission(role_id="r_app_admin", permission_code=c) for c, _ in codes]
            + [UserRole(user_id=ADMIN, role_id="r_app_admin")]
        )
        await s.commit()

    app = create_app(settings)
    app.state.sessionmaker = sm
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield {"client": c, "sm": sm, "settings": settings}
    await engine.dispose()


async def test_create_app_validates_code_and_uniqueness(env) -> None:
    c = env["client"]
    bad = await c.post("/v1/apps", headers=_hdr(ADMIN), json={"code": "Bad Code!", "name": "x"})
    assert bad.status_code == 400

    ok = await c.post("/v1/apps", headers=_hdr(ADMIN), json={"code": "purchase-system", "name": "采购系统"})
    assert ok.status_code == 200
    assert ok.json()["item"]["code"] == "purchase-system"

    dup = await c.post("/v1/apps", headers=_hdr(ADMIN), json={"code": "purchase-system", "name": "重复"})
    assert dup.status_code == 409


async def test_key_with_app_requires_ownership(env) -> None:
    """只有负责人或管理员能给应用签 key —— 否则账单可以挂到别人部门。"""
    c = env["client"]
    created = await c.post(
        "/v1/apps", headers=_hdr(ADMIN), json={"code": "wms", "name": "仓储", "owner_user_id": OWNER}
    )
    app_id = created.json()["item"]["id"]

    mine = await c.post("/v1/keys", headers=_hdr(OWNER), json={"name": "对接", "app_id": app_id})
    assert mine.status_code == 200
    assert mine.json()["item"]["app_id"] == app_id

    steal = await c.post("/v1/keys", headers=_hdr(OTHER), json={"name": "蹭账单", "app_id": app_id})
    assert steal.status_code == 403


async def test_disabled_app_rejects_new_keys(env) -> None:
    c = env["client"]
    created = await c.post("/v1/apps", headers=_hdr(ADMIN), json={"code": "crm", "name": "CRM"})
    app_id = created.json()["item"]["id"]

    off = await c.patch(f"/v1/apps/{app_id}", headers=_hdr(ADMIN), json={"status": "disabled"})
    assert off.status_code == 200

    r = await c.post("/v1/keys", headers=_hdr(ADMIN), json={"name": "x", "app_id": app_id})
    assert r.status_code == 400
    assert "停用" in r.text


async def test_usage_attribution_by_app(env) -> None:
    """按应用归因：能算出谁调了多少、花了多少，且平台内对话单独一行。"""
    from datetime import UTC, datetime

    from sqlalchemy.ext.asyncio import async_sessionmaker

    sm = async_sessionmaker(env["settings"] and build_engine(env["settings"]), expire_on_commit=False)
    engine = build_engine(env["settings"])
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        s.add(App(id="app_x", code="x-app", name="X 应用", owner_user_id=ADMIN, status="active"))
        await s.flush()
        s.add_all(
            [
                LlmUsage(
                    trace_id="t1",
                    user_id=ADMIN,
                    app_id="app_x",
                    total_tokens=100,
                    cost=0.5,
                    created_at=datetime.now(UTC),
                ),
                LlmUsage(
                    trace_id="t2",
                    user_id=ADMIN,
                    app_id="app_x",
                    total_tokens=300,
                    cost=1.5,
                    created_at=datetime.now(UTC),
                ),
                LlmUsage(
                    trace_id="t3", user_id=ADMIN, app_id="", total_tokens=50, cost=0.25, created_at=datetime.now(UTC)
                ),
            ]
        )
        await s.commit()

    r = await env["client"].get("/v1/admin/usage/by-app", headers=_hdr(ADMIN), params={"days": 7})
    assert r.status_code == 200
    body = r.json()
    by_id = {i["app_id"]: i for i in body["items"]}
    assert by_id["app_x"]["calls"] == 2
    assert by_id["app_x"]["tokens"] == 400
    assert by_id["app_x"]["cost"] == 2.0
    assert by_id["app_x"]["avg_cost"] == 1.0
    assert by_id[""]["name"] == "平台内对话"
    assert body["total_cost"] == 2.25
    await engine.dispose()


async def test_quota_by_app_is_independent(env) -> None:
    """应用配额只算自己的用量：另一个应用烧爆不该影响它。"""
    from datetime import UTC, datetime

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from eap.errors import QuotaExceeded

    engine = build_engine(env["settings"])
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        s.add_all(
            [
                App(id="app_a", code="app-a", name="A", owner_user_id=ADMIN, status="active"),
                App(id="app_b", code="app-b", name="B", owner_user_id=ADMIN, status="active"),
                LlmUsage(trace_id="ta", user_id=ADMIN, app_id="app_a", total_tokens=900, created_at=datetime.now(UTC)),
                LlmUsage(trace_id="tb", user_id=ADMIN, app_id="app_b", total_tokens=10, created_at=datetime.now(UTC)),
            ]
        )
        await s.flush()
        s.add(QuotaRule(id="q_a", scope="app", scope_id="app_a", period="day", token_limit=500, enabled=True))
        await s.commit()

        assert await used_tokens(s, scope="app", scope_id="app_a", period="day") == 900
        assert await used_tokens(s, scope="app", scope_id="app_b", period="day") == 10

        with pytest.raises(QuotaExceeded):
            await check(s, user_id=ADMIN, vendor_id="any", app_id="app_a")
        # 另一个应用不受影响
        await check(s, user_id=ADMIN, vendor_id="any", app_id="app_b")
    await engine.dispose()


async def test_unattributed_usage_has_empty_app_id(env) -> None:
    """平台内对话不伪造 app：空字符串就是"未归因"，账单里单独一行。"""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    engine = build_engine(env["settings"])
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        s.add(ApiKey(id="k1", user_id=ADMIN, prefix="sk-eap-personal", key_hash="x" * 64, status="active"))
        await s.commit()
        row = (await s.execute(select(ApiKey))).scalars().first()
        assert row.app_id is None
    await engine.dispose()
