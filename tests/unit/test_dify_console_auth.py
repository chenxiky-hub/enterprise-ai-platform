from __future__ import annotations

import base64
import json

import httpx
import respx

from eap.servers.dify.console import DifyConsoleClient
from eap.settings import DifySettings


@respx.mock
async def test_legacy_console_keeps_unencoded_login_and_bearer_token() -> None:
    def login(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["password"] == "test-legacy"
        return httpx.Response(200, json={"data": {"access_token": "legacy-token"}})

    def apps(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer legacy-token"
        assert "cookie" not in request.headers
        return httpx.Response(200, json={"data": [{"id": "app"}]})

    respx.post("https://dify.test/console/api/login").mock(side_effect=login)
    respx.get("https://dify.test/console/api/apps?page=1&limit=100").mock(side_effect=apps)
    client = DifyConsoleClient(
        DifySettings(
            console_base="https://dify.test", console_email="test@example.test", console_password="test-legacy"
        )
    )
    assert await client.list_apps() == [{"id": "app"}]


@respx.mock
async def test_cookie_console_preserves_server_cookie_names_and_renews_after_unauthorized() -> None:
    logins = 0

    def login(request: httpx.Request) -> httpx.Response:
        nonlocal logins
        assert base64.b64decode(json.loads(request.content)["password"]).decode() == "test-cookie"
        logins += 1
        return httpx.Response(
            200,
            json={"result": "success", "data": None},
            headers=[
                ("Set-Cookie", f"__Host-access_token=token-{logins}; Path=/; Secure; HttpOnly"),
                ("Set-Cookie", f"__Host-csrf_token=csrf-{logins}; Path=/; Secure"),
                ("Set-Cookie", "refresh_token=unused; Path=/; Secure; HttpOnly"),
            ],
        )

    def nodes(request: httpx.Request) -> httpx.Response:
        assert f"__Host-access_token=token-{logins}" in request.headers["Cookie"]
        assert f"__Host-csrf_token=csrf-{logins}" in request.headers["Cookie"]
        assert "refresh_token" not in request.headers["Cookie"]
        assert request.headers["X-CSRF-Token"] == f"csrf-{logins}"
        if logins == 1:
            return httpx.Response(401)
        return httpx.Response(200, json={"data": [{"id": "node"}]})

    respx.post("https://dify.test/console/api/login").mock(side_effect=login)
    respx.get("https://dify.test/console/api/apps/app/workflow-runs/run/node-executions").mock(side_effect=nodes)
    client = DifyConsoleClient(
        DifySettings(
            console_base="https://dify.test",
            console_email="test@example.test",
            console_password="test-cookie",
            console_auth_mode="cookie",
            app_id="app",
        )
    )
    assert await client.node_executions("run") == [{"id": "node"}]
    assert logins == 2
