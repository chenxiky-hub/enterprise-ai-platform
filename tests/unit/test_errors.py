from __future__ import annotations

import pytest
from fastapi import APIRouter
from httpx import ASGITransport, AsyncClient

from eap.app_factory import create_service_app
from eap.errors import AppError, ErrorCode, Forbidden, RateLimited
from tests.conftest import make_settings


def test_error_body_shape():
    body = Forbidden("无权限", details={"tool": "x"}).to_body("rid-1")
    assert body["error"] == {"code": "FORBIDDEN", "message": "无权限", "details": {"tool": "x"}}
    assert body["request_id"] == "rid-1"


def test_generic_error_hides_internals():
    err = AppError("boom")
    assert err.to_body()["error"]["code"] == ErrorCode.INTERNAL.value


@pytest.fixture()
def app():
    settings = make_settings()
    app = create_service_app(service_name="test-svc", title="t", settings=settings, enable_db=False)
    router = APIRouter()

    @router.get("/forbidden")
    def _forbidden():
        raise Forbidden("没这个权限")

    @router.get("/limited")
    def _limited():
        raise RateLimited(retry_after_s=2)

    @router.get("/boom")
    def _boom():
        raise ValueError("内部细节：数据库密码是 hunter2")

    app.include_router(router)
    return app


async def test_forbidden_maps_to_403(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/forbidden")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "FORBIDDEN"
    assert r.headers["x-request-id"]


async def test_rate_limited_sets_retry_after(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/limited")
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "2"


async def test_unhandled_error_does_not_leak(app):
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t") as c:
        r = await c.get("/boom")
    assert r.status_code == 500
    text = r.text
    assert "hunter2" not in text
    assert r.json()["error"]["code"] == "INTERNAL"
