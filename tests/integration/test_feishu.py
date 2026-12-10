from __future__ import annotations

import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from eap.auth_service.app import create_app as create_auth
from eap.db import Base
from eap.db.models import ExternalIdentity, User
from eap.feishu import API, LOGIN_COOKIE
from eap.platform_gateway.app import create_app as create_platform
from tests.conftest import make_settings

PUBLIC = "https://platform.test"


def _feishu_settings(**overrides: object) -> dict:
    return {
        "enabled": True,
        "app_id": "cli_test",
        "app_secret": "test-app-secret",
        "tenant_key": "tenant-test",
        "redirect_uri": f"{PUBLIC}/v1/auth/feishu/callback",
        **overrides,
    }


@respx.mock
async def test_feishu_login_through_gateway_uses_pkce_and_one_time_browser_state() -> None:
    settings = make_settings(
        auth={"mode": "hs256", "jwt_secret": "testing-only-platform-key-at-least-32-bytes"},
        dingtalk={"enabled": True, "app_key": "dt-app", "app_secret": "test-dt-secret"},
        feishu=_feishu_settings(auto_create_users=True),
    )
    auth = create_auth(settings)
    platform = create_platform(settings)
    auth.state.sessionmaker = platform.state.sessionmaker

    async def auth_request(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/auth/feishu/callback":
            assert request.method == "POST" and not request.url.query
        async with AsyncClient(transport=ASGITransport(app=auth), base_url=settings.urls.auth) as client:
            forwarded = await client.request(
                request.method,
                request.url.path,
                params=request.url.params,
                headers=request.headers,
                content=request.content,
            )
        return httpx.Response(forwarded.status_code, headers=forwarded.headers, content=forwarded.content)

    respx.route(url__regex=r"^http://127\.0\.0\.1:9001/v1/auth/").mock(side_effect=auth_request)
    upstream_login = respx.post(f"{API}/authen/v2/oauth/token").mock(
        return_value=httpx.Response(200, json={"code": 0, "access_token": "feishu-token"})
    )
    upstream_user = respx.get(f"{API}/authen/v1/user_info").mock(
        return_value=httpx.Response(
            200, json={"code": 0, "data": {"tenant_key": "tenant-test", "open_id": "ou_test", "name": "飞书成员"}}
        )
    )

    try:
        async with platform.state.engine.begin() as db:
            await db.run_sync(Base.metadata.create_all)
        async with AsyncClient(transport=ASGITransport(app=platform), base_url=PUBLIC) as browser:
            assert (await browser.get("/v1/auth/providers")).json() == {"dingtalk": True, "feishu": True}
            started = await browser.post("/v1/auth/feishu/authorize")
            params = parse_qs(urlsplit(started.json()["authorize_url"]).query)
            assert params["target_tenant"] == ["tenant-test"]
            assert params["code_challenge_method"] == ["S256"]
            assert "HttpOnly" in started.headers["set-cookie"] and "Secure" in started.headers["set-cookie"]
            assert (await browser.post("/v1/auth/feishu/exchange")).status_code == 401
            valid_state = params["state"][0]
            browser_key = browser.cookies.get(LOGIN_COOKIE)
            assert browser_key and browser_key != valid_state
            async with AsyncClient(transport=ASGITransport(app=platform), base_url=PUBLIC) as outsider:
                outsider.cookies.set(LOGIN_COOKIE, valid_state)
                rejected = await outsider.get("/v1/auth/feishu/callback", params={"state": valid_state, "code": "code"})
                assert rejected.headers["location"] == "/?fs_error=1"
            confirmed = await browser.get("/v1/auth/feishu/callback", params={"state": valid_state, "code": "code"})
            assert confirmed.headers["location"] == "/?fs_login=1"
            assert upstream_login.call_count == 0
            logged_in = await browser.post("/v1/auth/feishu/exchange")
            assert logged_in.status_code == 200, logged_in.text
            assert logged_in.json()["user"]["display_name"] == "飞书成员"
            assert logged_in.json()["access_token"] and logged_in.json()["refresh_token"]
            assert logged_in.json()["permissions"] == []
            body = json.loads(upstream_login.calls.last.request.content)
            digest = hashlib.sha256(body["code_verifier"].encode()).digest()
            assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == params["code_challenge"][0]
            assert upstream_user.calls.last.request.headers["Authorization"] == "Bearer feishu-token"
            browser.cookies.set(LOGIN_COOKIE, browser_key, path="/v1/auth/feishu")
            assert (await browser.post("/v1/auth/feishu/exchange")).status_code == 401
            assert upstream_login.call_count == 1
            browser.cookies.clear()

            upstream_user.mock(
                return_value=httpx.Response(
                    200, json={"code": 0, "data": {"tenant_key": "other-tenant", "open_id": "ou_other"}}
                )
            )
            started = await browser.post("/v1/auth/feishu/authorize")
            state = parse_qs(urlsplit(started.json()["authorize_url"]).query)["state"][0]
            await browser.get("/v1/auth/feishu/callback", params={"state": state, "code": "other-code"})
            assert (await browser.post("/v1/auth/feishu/exchange")).status_code == 403
        async with platform.state.sessionmaker() as db:
            assert len((await db.scalars(select(ExternalIdentity))).all()) == 1
    finally:
        await auth.state.engine.dispose()
        await platform.state.engine.dispose()


@respx.mock
async def test_feishu_directory_import_is_idempotent_and_preserves_platform_disable() -> None:
    app = create_platform(make_settings(feishu=_feishu_settings(directory_enabled=True)))
    respx.post(f"{API}/auth/v3/tenant_access_token/internal").mock(
        return_value=httpx.Response(200, json={"code": 0, "tenant_access_token": "directory-token"})
    )

    def users(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer directory-token"
        assert request.url.params["user_id_type"] == "open_id"
        items = [{"open_id": "ou_buyer", "name": "采购员"}] if request.url.params["department_id"] == "od_buy" else []
        return httpx.Response(200, json={"code": 0, "data": {"items": items, "has_more": False}})

    respx.get(f"{API}/contact/v3/users/find_by_department").mock(side_effect=users)
    respx.get(f"{API}/contact/v3/departments/0/children").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"items": [{"open_department_id": "od_buy", "name": "采购"}], "has_more": False},
            },
        ),
    )
    respx.get(f"{API}/contact/v3/departments/od_buy/children").mock(
        return_value=httpx.Response(200, json={"code": 0, "data": {"items": [], "has_more": False}})
    )
    try:
        async with app.state.engine.begin() as db:
            await db.run_sync(Base.metadata.create_all)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url=PUBLIC, headers={"x-eap-user-id": "tester"}
        ) as client:
            first = await client.post("/v1/admin/feishu/sync")
            assert first.status_code == 200, first.text
            assert first.json() == {"departments": 2, "members": 1, "created": 1}
            data = (await client.get("/v1/admin/feishu/directory")).json()
            member = data["items"][0]
            assert member["department"] == "采购"
            async with app.state.sessionmaker() as db:
                user = await db.get(User, member["id"])
                assert user is not None
                user.status = "disabled"
                await db.commit()
            assert (await client.post("/v1/admin/feishu/sync")).json()["created"] == 0
            updated = (await client.get("/v1/admin/feishu/directory")).json()
            assert updated["total"] == 1 and updated["items"][0]["status"] == "disabled"
    finally:
        await app.state.engine.dispose()
