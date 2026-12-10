"""模型订阅：闸门、申请、审批。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import ModelEntry, ModelSubscription, ModelVendor, User
from eap.errors import Forbidden
from eap.platform_gateway.app import create_app
from eap.platform_gateway.subscriptions import ensure_subscribed
from eap.security import Identity
from tests.conftest import make_settings

SUPER = Identity(user_id="u_admin", roles=("platform_admin",), dev_mode=False)
PEON = Identity(user_id="u_peon", roles=("planner",), dev_mode=False)


@pytest.fixture()
async def env(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'sub.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    async with session_scope(sm) as sess:
        sess.add(
            User(
                id="u_peon",
                username="peon",
                user_type="dingtalk_employee",
                password_hash="x",
                dingtalk_user_id="dt_peon",
            )
        )
        sess.add(
            User(
                id="u_admin",
                username="admin2",
                user_type="dingtalk_employee",
                password_hash="x",
                dingtalk_user_id="dt_admin",
            )
        )
        # 没有 relationship() 时 SQLAlchemy 不保证插入顺序，先 flush 父行再插子行
        sess.add(ModelVendor(id="v1", name="deepseek", base_url="https://api.deepseek.com/v1"))
        await sess.flush()
        sess.add(ModelEntry(id="m1", vendor_id="v1", model_name="deepseek-chat", label="DS", published=True))
    await engine.dispose()
    return s


async def _sess(s):
    return build_sessionmaker(build_engine(s))()


# ---------------- 闸门 ----------------
async def test_gate_blocks_without_subscription(env):
    sm = build_sessionmaker(build_engine(env))
    async with session_scope(sm) as sess:
        with pytest.raises(Forbidden) as ei:
            await ensure_subscribed(sess, PEON, "m1")
    assert "模型订阅" in ei.value.message


async def test_gate_allows_active_subscription(env):
    sm = build_sessionmaker(build_engine(env))
    async with session_scope(sm) as sess:
        sess.add(ModelSubscription(id="s1", user_id="u_peon", model_id="m1", status="active"))
    async with session_scope(sm) as sess:
        await ensure_subscribed(sess, PEON, "m1")  # 不抛错即通过


async def test_gate_ignores_pending(env):
    sm = build_sessionmaker(build_engine(env))
    async with session_scope(sm) as sess:
        sess.add(ModelSubscription(id="s2", user_id="u_peon", model_id="m1", status="pending"))
    async with session_scope(sm) as sess:
        with pytest.raises(Forbidden):
            await ensure_subscribed(sess, PEON, "m1")


async def test_gate_allows_superuser(env):
    """超管不需要订阅（他就是发布模型的人）。"""
    sm = build_sessionmaker(build_engine(env))
    async with session_scope(sm) as sess:
        sess.add(
            User(
                id="u_admin2",
                username="a2",
                user_type="dingtalk_employee",
                password_hash="x",
                dingtalk_user_id="dt_a2",
                is_superuser=True,
            )
        )
    async with session_scope(sm) as sess:
        await ensure_subscribed(sess, Identity(user_id="u_admin2"), "m1")  # 不抛错即通过


async def test_gate_denies_normal_user_without_grants(env):
    """普通员工即使状态正常，没有订阅也拿不到模型。"""
    sm = build_sessionmaker(build_engine(env))
    async with session_scope(sm) as sess:
        sess.add(
            User(
                id="u_plain",
                username="plain",
                user_type="dingtalk_employee",
                password_hash="x",
                dingtalk_user_id="dt_p",
            )
        )
    async with session_scope(sm) as sess:
        with pytest.raises(Forbidden):
            await ensure_subscribed(sess, Identity(user_id="u_plain"), "m1")


# ---------------- 接口 ----------------
def _hdr(uid: str = "u_peon") -> dict:
    return {"x-eap-user-id": uid}


async def test_available_models_show_status(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        body = (await c.get("/v1/models/available", headers=_hdr())).json()
    assert body["count"] == 1
    assert body["items"][0]["id"] == "m1"
    assert body["items"][0]["vendor_display"] == "deepseek"


async def test_subscribe_then_duplicate_conflict(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r1 = await c.post("/v1/models/m1/subscribe", headers=_hdr(), json={"note": "做采购分析"})
        assert r1.status_code == 200 and r1.json()["status"] == "pending"
        r2 = await c.post("/v1/models/m1/subscribe", headers=_hdr(), json={})
        assert r2.status_code == 409


async def test_admin_decide_activates(env):
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await c.post("/v1/models/m1/subscribe", headers=_hdr(), json={})
        # 取出 sub id
        subs = (await c.get("/v1/admin/subscriptions?status=pending", headers=_hdr("u_admin"))).json()
        assert subs["count"] == 1
        sub_id = subs["items"][0]["id"]
        r = await c.post(f"/v1/admin/subscriptions/{sub_id}/decide", headers=_hdr("u_admin"), json={"approve": True})
        assert r.json()["status"] == "active"
        # 再审批一次应冲突
        again = await c.post(
            f"/v1/admin/subscriptions/{sub_id}/decide", headers=_hdr("u_admin"), json={"approve": True}
        )
        assert again.status_code == 409
