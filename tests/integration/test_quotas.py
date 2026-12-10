"""配额与告警：两级限制、周期计算、告警去重。

为什么这些必须测：
  配额是"拦截型"逻辑——算错了要么放行（烧钱不设防），要么误杀（用户以为坏了）。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import LlmUsage, ModelEntry, ModelVendor, QuotaAlert, User
from eap.errors import QuotaExceeded
from eap.platform_gateway.app import create_app
from eap.quotas.service import check, evaluate_alerts, period_key, period_start
from tests.conftest import make_settings

HDR = {"x-eap-user-id": "u_admin"}


# ---------------------------------------------------------------- 纯函数
def test_period_key_day_and_month():
    now = datetime(2026, 10, 24, 15, 30, tzinfo=UTC)
    assert period_key("day", now) == "2026-10-24"
    assert period_key("month", now) == "2026-10"
    assert period_start("day", now) == datetime(2026, 10, 24, tzinfo=UTC)
    assert period_start("month", now) == datetime(2026, 10, 1, tzinfo=UTC)


# ---------------------------------------------------------------- 夹具
@pytest.fixture()
async def env(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'q.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    # 分两次提交：SQLite 会在插入时立刻校验外键，厂商必须先落库
    async with session_scope(sm) as sess:
        sess.add(ModelVendor(id="mv_test", name="mv_test", base_url="http://x", enabled=True))
        sess.add(
            User(
                id="u_admin",
                username="admin",
                display_name="管理员",
                user_type="dingtalk_employee",
                dingtalk_user_id="dt_admin",  # CHECK 约束要求员工必须有钉钉 ID
            )
        )
    async with session_scope(sm) as sess:
        sess.add(ModelEntry(id="m_test", vendor_id="mv_test", model_name="m", label="M", enabled=True))
    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c, sm, s
    await engine.dispose()


async def _add_usage(sm, *, prompt=100, completion=100, vendor="mv_test", user="u_admin", model="m_test"):
    async with session_scope(sm) as sess:
        sess.add(
            LlmUsage(
                user_id=user,
                source="external_api",
                entry="openai_compat",
                model_id=model,
                vendor=vendor,
                model_name="m",
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=prompt + completion,
                created_at=datetime.now(UTC),
            )
        )


# ---------------------------------------------------------------- 规则 CRUD
async def test_create_vendor_rule(env):
    c, _, _ = env
    r = await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={"scope": "vendor", "scope_id": "mv_test", "period": "day", "token_limit": 1000},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scope"] == "vendor"
    assert body["used_tokens"] == 0
    assert body["alert_pcts"] == [80, 100]


async def test_duplicate_scope_period_conflicts(env):
    c, _, _ = env
    body = {"scope": "vendor", "scope_id": "mv_test", "period": "day", "token_limit": 500}
    assert (await c.post("/v1/admin/quotas", headers=HDR, json=body)).status_code == 200
    r = await c.post("/v1/admin/quotas", headers=HDR, json=body)
    assert r.status_code == 409


async def test_unknown_scope_target_rejected(env):
    c, _, _ = env
    r = await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={"scope": "user", "scope_id": "u_ghost", "period": "day", "token_limit": 1},
    )
    assert r.status_code in (400, 422)


# ---------------------------------------------------------------- 拦截
async def test_vendor_rule_blocks_when_exceeded(env):
    c, sm, _ = env
    await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={"scope": "vendor", "scope_id": "mv_test", "period": "day", "token_limit": 300},
    )
    await _add_usage(sm, prompt=100, completion=100)  # 200
    async with session_scope(sm) as sess:
        await check(sess, user_id="u_admin", vendor_id="mv_test")  # 未超，不抛

    await _add_usage(sm, prompt=100, completion=100)  # 400 > 300
    async with session_scope(sm) as sess:
        with pytest.raises(QuotaExceeded) as exc:
            await check(sess, user_id="u_admin", vendor_id="mv_test")
        assert exc.value.code.value == "QUOTA_EXCEEDED"
        assert exc.value.details["used"] == 400


async def test_user_rule_blocks_across_vendors(env):
    c, sm, _ = env
    await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={"scope": "user", "scope_id": "u_admin", "period": "day", "token_limit": 100},
    )
    await _add_usage(sm, prompt=60, completion=60)  # 120 > 100
    async with session_scope(sm) as sess:
        with pytest.raises(QuotaExceeded):
            await check(sess, user_id="u_admin", vendor_id="mv_other_unknown")


async def test_zero_limit_means_unlimited(env):
    c, sm, _ = env
    await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={"scope": "vendor", "scope_id": "mv_test", "period": "day", "token_limit": 0},
    )
    await _add_usage(sm, prompt=9999, completion=9999)
    async with session_scope(sm) as sess:
        await check(sess, user_id="u_admin", vendor_id="mv_test")  # 不抛


async def test_disabled_rule_not_enforced(env):
    c, sm, _ = env
    r = await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={"scope": "vendor", "scope_id": "mv_test", "period": "day", "token_limit": 10},
    )
    rid = r.json()["id"]
    await c.patch(f"/v1/admin/quotas/{rid}", headers=HDR, json={"enabled": False})
    await _add_usage(sm, prompt=50, completion=50)
    async with session_scope(sm) as sess:
        await check(sess, user_id="u_admin", vendor_id="mv_test")


# ---------------------------------------------------------------- 告警
async def test_alert_created_once_per_threshold(env):
    c, sm, _ = env
    await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={
            "scope": "vendor",
            "scope_id": "mv_test",
            "period": "day",
            "token_limit": 1000,
            "alert_pcts": [80, 100],
        },
    )
    await _add_usage(sm, prompt=400, completion=400)  # 80%
    first = await evaluate_alerts(sm, user_id="u_admin", vendor_id="mv_test")
    assert [a["threshold_pct"] for a in first] == [80]

    # 再评估一次：同一阈值不应重复落库
    again = await evaluate_alerts(sm, user_id="u_admin", vendor_id="mv_test")
    assert again == []

    # 达到 100% 时新增一条 block 级
    await _add_usage(sm, prompt=150, completion=150)
    third = await evaluate_alerts(sm, user_id="u_admin", vendor_id="mv_test")
    assert [a["threshold_pct"] for a in third] == [100]

    async with session_scope(sm) as sess:
        rows = (await sess.execute(__import__("sqlalchemy").select(QuotaAlert))).scalars().all()
        assert len(rows) == 2
        assert {r.level for r in rows} == {"warn", "block"}


async def test_alerts_endpoint_and_ack(env):
    c, sm, _ = env
    await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={"scope": "vendor", "scope_id": "mv_test", "period": "day", "token_limit": 100},
    )
    await _add_usage(sm, prompt=60, completion=60)
    await evaluate_alerts(sm, user_id="u_admin", vendor_id="mv_test")

    lst = await c.get("/v1/admin/quota-alerts", headers=HDR)
    assert lst.status_code == 200
    items = lst.json()["items"]
    assert len(items) >= 1
    assert items[0]["scope_label"] == "mv_test"

    ack = await c.post(f"/v1/admin/quota-alerts/{items[0]['id']}/ack", headers=HDR)
    assert ack.status_code == 200
    assert (await c.get("/v1/admin/quota-alerts?status=open", headers=HDR)).json()["count"] == len(items) - 1


async def test_my_quotas_shows_vendor_and_personal(env):
    c, _sm, _ = env
    await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={"scope": "vendor", "scope_id": "mv_test", "period": "day", "token_limit": 1000},
    )
    await c.post(
        "/v1/admin/quotas",
        headers=HDR,
        json={"scope": "user", "scope_id": "u_admin", "period": "day", "token_limit": 500},
    )
    r = await c.get("/v1/quotas/me", headers=HDR)
    assert r.status_code == 200
    assert r.json()["count"] == 2
