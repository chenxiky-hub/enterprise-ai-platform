"""成本账单接口：维度校验与返回结构。

金额本身由 test_cost_bill.py 钉住；这里只保证"接口层不把口径弄丢"：
未配价笔数必须在返回里，非法维度要 400 而不是 500。
（测试环境 auth.mode=disabled，权限校验被跳过，权限由 e2e/真机验）
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, build_sessionmaker
from eap.db.models import Department, LlmUsage, User, UserDepartment
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings

HDR = {"x-eap-user-id": "u_admin"}


@pytest.fixture()
async def env(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'costapi.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    async with sm() as sess:
        sess.add_all(
            [
                User(
                    id="u_admin",
                    username="admin",
                    display_name="管理员",
                    user_type="dingtalk_employee",
                    dingtalk_user_id="dt_admin",
                    is_superuser=True,
                ),
                Department(dept_id="d1", name="采购部", parent_id="", path="总部/采购部"),
                UserDepartment(user_id="u_admin", dept_id="d1", is_primary=True),
                LlmUsage(
                    trace_id="t1",
                    user_id="u_admin",
                    source="platform_chat",
                    entry="web_chat",
                    agent="purchase_analyst",
                    model_id="deepseek-chat",
                    vendor="deepseek",
                    model_name="deepseek-chat",
                    prompt_tokens=1000,
                    completion_tokens=1000,
                    total_tokens=2000,
                    cost=0.012,
                    price_id="mp_x",
                    created_at=datetime.now(UTC),
                ),
            ]
        )
        await sess.commit()
    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c, sm
    await engine.dispose()


async def test_bill_api_returns_totals_and_rows(env):
    c, _sm = env
    r = await c.get("/v1/admin/cost/bill?group_by=dept", headers=HDR)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["group_by"] == "dept"
    assert body["totals"]["cost"] == pytest.approx(0.012)
    assert body["totals"]["unpriced_calls"] == 0
    assert body["rows"][0]["label"] == "采购部"
    assert body["rows"][0]["share"] == pytest.approx(1.0)
    assert "daily" in body and "prev_totals" in body


async def test_bill_api_rejects_unknown_dimension(env):
    c, _sm = env
    r = await c.get("/v1/admin/cost/bill?group_by=department", headers=HDR)
    assert r.status_code == 400, r.text
    assert "group_by_options" in r.json()["error"]["details"]
