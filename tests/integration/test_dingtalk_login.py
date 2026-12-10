"""钉钉扫码登录：回调跳转与一次性票据。

为什么这些必须测：
  * 回调是**浏览器 GET**，返回 302。如果 302 到错误地址，用户看到的是白屏，
    而且钉钉不会告诉你原因。
  * 票据必须一次性 —— 否则被人拿到就能反复换取令牌。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from eap.auth_service.app import create_app as create_auth_app
from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.models import User
from eap.dingtalk import login as dt_login
from tests.conftest import make_settings


@pytest.fixture()
async def client(tmp_path):
    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'dt.db'}"})
    s.auth.mode = "hs256"
    s.auth.jwt_secret = type(s.auth.jwt_secret)("test-secret-at-least-32-bytes-long!!")
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    async with session_scope(sm) as sess:
        sess.add(
            User(
                id="u_dt",
                user_type="dingtalk_employee",
                username="dt_user",
                display_name="钉钉用户",
                password_hash="!x!",
                dingtalk_user_id="dt_1",
                status="active",
            )
        )
    app = create_auth_app(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        yield c, s
    await engine.dispose()


async def test_config_reports_disabled_when_not_configured(client):
    c, _ = client
    r = await c.get("/v1/auth/dingtalk/config")
    assert r.status_code == 200
    assert r.json()["enabled"] is False


async def test_qrcode_rejects_when_not_configured(client):
    c, _ = client
    r = await c.post("/v1/auth/dingtalk/qrcode")
    assert r.status_code == 400
    assert "钉钉" in r.json()["error"]["message"]


async def test_qrcode_returns_authorize_url(monkeypatch, client):
    c, s = client
    s.dingtalk.enabled = True
    s.dingtalk.app_key = "dingtest"
    s.dingtalk.app_secret = type(s.dingtalk.app_secret)("secret")
    r = await c.post("/v1/auth/dingtalk/qrcode")
    assert r.status_code == 200
    body = r.json()
    assert "login.dingtalk.com/oauth2/auth" in body["authorize_url"]
    assert "client_id=dingtest" in body["authorize_url"]
    # 回调地址必须来自"浏览器访问的地址"，不是内部 9001
    from urllib.parse import parse_qs, unquote, urlparse

    q = parse_qs(urlparse(body["authorize_url"]).query)
    redirect = unquote(q["redirect_uri"][0])
    assert redirect == "http://testserver/v1/auth/dingtalk/callback"
    assert body["state"]


async def test_callback_without_code_redirects_to_login(monkeypatch, client):
    c, s = client
    s.dingtalk.enabled = True
    s.dingtalk.app_key = "dingtest"
    s.dingtalk.app_secret = type(s.dingtalk.app_secret)("secret")
    r = await c.get("/v1/auth/dingtalk/callback", follow_redirects=False)
    assert r.status_code == 302
    assert "dt_error=" in r.headers["location"]
    assert r.headers["location"].startswith("http://testserver/")


async def test_callback_with_bad_state_redirects_with_error(monkeypatch, client):
    c, s = client
    s.dingtalk.enabled = True
    s.dingtalk.app_key = "dingtest"
    s.dingtalk.app_secret = type(s.dingtalk.app_secret)("secret")
    r = await c.get("/v1/auth/dingtalk/callback?code=abc&state=forged", follow_redirects=False)
    assert r.status_code == 302
    assert "dt_error=" in r.headers["location"]


async def test_exchange_rejects_bad_ticket(client):
    c, _ = client
    r = await c.post("/v1/auth/dingtalk/exchange", json={"ticket": "not-a-real-ticket-123"})
    assert r.status_code == 401


async def test_ticket_is_single_use(client):
    c, _ = client
    ticket = dt_login.new_login_ticket("u_dt")
    first = await c.post("/v1/auth/dingtalk/exchange", json={"ticket": ticket})
    assert first.status_code == 200
    assert first.json()["access_token"]
    second = await c.post("/v1/auth/dingtalk/exchange", json={"ticket": ticket})
    assert second.status_code == 401, "票据必须一次性"


async def test_expired_ticket_rejected(client, monkeypatch):
    c, _ = client
    ticket = dt_login.new_login_ticket("u_dt")
    # 把过期时间拨到过去
    uid, _exp = dt_login._TICKETS[ticket]
    dt_login._TICKETS[ticket] = (uid, 0)
    r = await c.post("/v1/auth/dingtalk/exchange", json={"ticket": ticket})
    assert r.status_code == 401
