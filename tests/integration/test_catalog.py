"""能力目录与部门分摊。

钉住四条不变量：

1. **目录带版本与 etag**：接入方要能轮询"契约变了没有"，而不是靠群里通知
2. **If-None-Match 命中返回 304**：轮询成本必须足够低，否则没人会轮询
3. **两个分摊口径不能混**：按应用（系统成本）与按使用人（人力成本）回答不同问题
4. **未配价的调用要显式提示**：成本 0 不代表免费，不提示财务会误判
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine
from eap.db.models import App, LlmUsage, ModelEntry, ModelVendor, Permission, Role, RolePermission, User, UserRole
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings

ADMIN = "u_cat_admin"


def _hdr(uid: str) -> dict:
    return {"x-eap-user-id": uid}


@pytest.fixture()
async def env(tmp_path):
    from datetime import UTC, datetime

    from sqlalchemy.ext.asyncio import async_sessionmaker

    settings = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'cat.db'}"})
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.now(UTC)
    async with sm() as s:
        s.add_all(
            [
                Permission(id="admin:usage:read", code="admin:usage:read", description="看用量"),
                Role(id="r_cat", code="cat_admin", name="目录管理员"),
                User(
                    id=ADMIN,
                    username="cat_admin",
                    display_name="管理员",
                    status="active",
                    user_type="local",
                    department="IT中心",
                ),
                User(
                    id="u_purchase",
                    username="buyer",
                    display_name="采购员",
                    status="active",
                    user_type="local",
                    department="采购部",
                ),
            ]
        )
        # 先落用户/厂商，再落有外键的（App.owner_user_id → users.id）：
        # 没有 relationship 的对象，SQLAlchemy 不保证插入顺序，一次 add_all 会撞外键。
        await s.flush()
        s.add_all(
            [
                ModelVendor(id="v1", name="deepseek", base_url="https://api.deepseek.com/v1"),
                App(
                    id="app_p",
                    code="purchase",
                    name="采购系统",
                    owner_user_id=ADMIN,
                    status="active",
                    department="采购部",
                ),
            ]
        )
        await s.flush()
        s.add(ModelEntry(id="deepseek-chat", vendor_id="v1", model_name="deepseek-chat", label="DeepSeek V3"))
        s.add_all(
            [
                RolePermission(role_id="r_cat", permission_code="admin:usage:read"),
                UserRole(user_id=ADMIN, role_id="r_cat"),
                # 一条归因到应用，一条平台内对话（未归因），一条未配价
                LlmUsage(trace_id="a1", user_id=ADMIN, app_id="app_p", total_tokens=100, cost=1.0, created_at=now),
                LlmUsage(trace_id="a2", user_id="u_purchase", app_id="", total_tokens=200, cost=0.5, created_at=now),
                LlmUsage(trace_id="a3", user_id="u_purchase", app_id="", total_tokens=300, cost=0.0, created_at=now),
            ]
        )
        await s.commit()

    app = create_app(settings)
    app.state.sessionmaker = sm
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield {"client": c, "sm": sm}
    await engine.dispose()


async def test_catalog_shape_and_etag(env) -> None:
    r = await env["client"].get("/v1/catalog", headers=_hdr(ADMIN))
    assert r.status_code == 200
    body = r.json()
    assert body["catalog_version"] == "1.0.0"
    assert body["etag"].startswith('W/"'), "ETag 必须带引号（RFC 9110）"
    sections = body["sections"]
    assert sections["models"][0]["id"] == "deepseek-chat"
    assert sections["models"][0]["label"] == "DeepSeek V3"
    assert any(e["path"] == "/v1/chat/completions" for e in sections["endpoints"])
    assert "versioning" in body


async def test_catalog_304_on_matching_etag(env) -> None:
    first = await env["client"].get("/v1/catalog", headers=_hdr(ADMIN))
    tag = first.json()["etag"]

    again = await env["client"].get("/v1/catalog", headers={**_hdr(ADMIN), "If-None-Match": tag})
    assert again.status_code == 304
    assert again.content == b""

    # 换一个 etag 就必须回内容，不能"随便给个 304"
    stale = await env["client"].get("/v1/catalog", headers={**_hdr(ADMIN), "If-None-Match": 'W/"deadbeef"'})
    assert stale.status_code == 200


async def test_catalog_version_is_lightweight(env) -> None:
    r = await env["client"].get("/v1/catalog/version", headers=_hdr(ADMIN))
    assert r.status_code == 200
    body = r.json()
    assert "counts" in body and "etag" in body
    assert body["counts"]["models"] == 1


async def test_department_split_by_app_and_user(env) -> None:
    """按应用口径：应用归属部门；按使用人口径：使用人所在部门。两者不能混。"""
    by_app = (
        await env["client"].get(
            "/v1/admin/usage/by-department", headers=_hdr(ADMIN), params={"days": 7, "basis": "app"}
        )
    ).json()
    app_map = {i["department"]: i for i in by_app["items"]}
    assert app_map["采购部"]["calls"] == 1 and app_map["采购部"]["cost"] == 1.0
    assert app_map["平台内对话 / 未归因"]["calls"] == 2

    by_user = (
        await env["client"].get(
            "/v1/admin/usage/by-department", headers=_hdr(ADMIN), params={"days": 7, "basis": "user"}
        )
    ).json()
    user_map = {i["department"]: i for i in by_user["items"]}
    assert user_map["采购部"]["calls"] == 2  # 采购员发起的两条
    assert user_map["IT中心"]["calls"] == 1

    # 两个口径的总成本必须相等（同一批调用，只是分摊方式不同）
    assert abs(by_app["total_cost"] - by_user["total_cost"]) < 1e-9


async def test_unpriced_calls_are_flagged(env) -> None:
    """成本 0 不等于免费：必须显式告诉使用者有几条没配价。"""
    r = await env["client"].get(
        "/v1/admin/usage/by-department", headers=_hdr(ADMIN), params={"days": 7, "basis": "user"}
    )
    body = r.json()
    assert body["unpriced_calls"] == 1
    assert "不是免费" in body["unpriced_hint"]
