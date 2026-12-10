"""Agent 管理：CRUD 与"不能停用最后一个"的保护。

这条保护不是洁癖：编排层只读启用的 Agent，
一旦全部停用，任务模式会返回一个"没有任何步骤"的空计划 —— 用户只会觉得"坏了"。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import AgentDef
from eap.platform_gateway.app import create_app
from tests.conftest import make_settings

HDR = {"x-eap-user-id": "u_admin"}


@pytest.fixture()
async def env(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'ag.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    async with session_scope(sm) as sess:
        sess.add(
            AgentDef(
                name="only_one",
                display_name="唯一角色",
                role="executor",
                description="",
                system_prompt="",
                allowed_tools=json.dumps(["ifs.order_status"]),
                max_rounds=2,
                enabled=True,
            )
        )
    app = create_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c, sm
    await engine.dispose()


async def test_list_returns_full_config(env):
    c, _ = env
    r = await c.get("/v1/admin/agents", headers=HDR)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 1
    assert body["items"][0]["allowed_tools"] == ["ifs.order_status"]


async def test_create_and_delete(env):
    c, _ = env
    r = await c.post(
        "/v1/admin/agents",
        headers=HDR,
        json={
            "name": "inv",
            "display_name": "库存",
            "role": "executor",
            "description": "查库存",
            "system_prompt": "查库存",
            "allowed_tools": [],
            "max_rounds": 2,
        },
    )
    assert r.status_code == 200, r.text
    assert (await c.get("/v1/admin/agents", headers=HDR)).json()["count"] == 2

    assert (await c.delete("/v1/admin/agents/inv", headers=HDR)).status_code == 200
    assert (await c.get("/v1/admin/agents", headers=HDR)).json()["count"] == 1


async def test_duplicate_name_conflicts(env):
    c, _ = env
    r = await c.post(
        "/v1/admin/agents",
        headers=HDR,
        json={"name": "only_one", "display_name": "重复", "role": "executor"},
    )
    assert r.status_code == 409


async def test_invalid_role_rejected(env):
    c, _ = env
    r = await c.post(
        "/v1/admin/agents",
        headers=HDR,
        json={"name": "x1", "display_name": "X", "role": "神"},
    )
    assert r.status_code in (400, 422)


async def test_cannot_disable_last_enabled_agent(env):
    c, _ = env
    r = await c.patch("/v1/admin/agents/only_one", headers=HDR, json={"enabled": False})
    assert r.status_code == 409, r.text
    assert "至少" in r.json()["error"]["message"]


async def test_can_disable_when_another_enabled(env):
    c, _ = env
    await c.post(
        "/v1/admin/agents",
        headers=HDR,
        json={"name": "second", "display_name": "第二", "role": "executor"},
    )
    r = await c.patch("/v1/admin/agents/only_one", headers=HDR, json={"enabled": False})
    assert r.status_code == 200
    assert r.json()["enabled"] is False


async def test_unknown_agent_404(env):
    c, _ = env
    assert (await c.patch("/v1/admin/agents/nope", headers=HDR, json={"enabled": False})).status_code == 404
    assert (await c.delete("/v1/admin/agents/nope", headers=HDR)).status_code == 404
