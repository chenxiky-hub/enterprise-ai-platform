"""端到端：登录 → 拿 token → 带 token 调 MCP 工具 → 数据范围与权限生效。"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from eap.auth_service.app import create_app as create_auth_app
from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import User
from eap.db.seed import seed
from eap.security.passwords import hash_password
from eap.servers.ifs.app import create_app as create_ifs_app
from tests.conftest import make_settings

SECRET = "flow-test-secret-0123456789abcdef"


@pytest.fixture()
async def settings_ready(tmp_path):
    s = make_settings(
        auth={"mode": "hs256", "jwt_secret": SECRET}, db={"url": f"sqlite+aiosqlite:///{tmp_path / 'flow.db'}"}
    )
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    async with session_scope(sm) as session:
        await seed(session)
        session.add(
            User(
                id="u_nobody",
                username="nobody",
                user_type="external",
                display_name="无角色用户",
                password_hash=hash_password("Nobody@123"),
                company_name="测试公司",
            )
        )
    await engine.dispose()
    return s


async def _login(settings, username: str, password: str):
    app = create_auth_app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://auth") as c:
        return await c.post("/v1/auth/login", json={"username": username, "password": password})


async def _call_tool(settings, token: str, order_no: str):
    app = create_ifs_app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://ifs") as c:
        r = await c.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "ifs.order_status", "arguments": {"order_no": order_no}},
            },
            headers={"authorization": f"Bearer {token}"},
        )
    return r


async def test_login_success_and_profile(settings_ready):
    r = await _login(settings_ready, "planner", "Planner@123")
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer"
    assert body["user"]["user_type"] == "dingtalk_employee"
    assert body["refresh_token"]

    app = create_auth_app(settings_ready)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://auth") as c:
        me = await c.get("/v1/auth/me", headers={"authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200
    assert "tool:ifs.order_status:call" in me.json()["permissions"]


async def test_bad_password_is_401(settings_ready):
    r = await _login(settings_ready, "planner", "wrong-password")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "UNAUTHENTICATED"


async def test_external_user_can_login(settings_ready):
    r = await _login(settings_ready, "supplier_demo", "Supplier@123")
    assert r.status_code == 200
    assert r.json()["user"]["user_type"] == "external"


async def test_token_grants_tool_access_and_scope(settings_ready):
    login = await _login(settings_ready, "planner", "Planner@123")
    token = login.json()["access_token"]
    r = await _call_tool(settings_ready, token, "PO202403210003")
    payload = json.loads(r.json()["result"]["content"][0]["text"])
    assert payload["ok"] is True
    assert payload["meta"]["scope"] == "warehouse=NB"


async def test_tool_call_without_token_is_401(settings_ready):
    app = create_ifs_app(settings_ready)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://ifs") as c:
        r = await c.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "ifs.order_status", "arguments": {"order_no": "PO202403210003"}},
            },
        )
    assert r.status_code == 401


async def test_user_without_role_is_403(settings_ready):
    login = await _login(settings_ready, "nobody", "Nobody@123")
    assert login.status_code == 200
    r = await _call_tool(settings_ready, login.json()["access_token"], "PO202403210003")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "FORBIDDEN"


async def test_refresh_rotates_and_old_token_dies(settings_ready):
    login = await _login(settings_ready, "planner", "Planner@123")
    old_refresh = login.json()["refresh_token"]
    app = create_auth_app(settings_ready)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://auth") as c:
        first = await c.post("/v1/auth/refresh", json={"refresh_token": old_refresh})
        assert first.status_code == 200
        assert first.json()["refresh_token"] != old_refresh

        reuse = await c.post("/v1/auth/refresh", json={"refresh_token": old_refresh})
        assert reuse.status_code == 401
