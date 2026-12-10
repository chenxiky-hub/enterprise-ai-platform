"""MCP 网关端到端（ASGI）：转发、拒绝、审计落库。"""

from __future__ import annotations

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from eap.db import Base, build_engine, session_scope
from eap.db.models import AuditLog
from eap.mcp_gateway.app import create_app
from tests.conftest import make_settings

TOOLS_PAYLOAD = {
    "jsonrpc": "2.0",
    "id": "1",
    "result": {
        "tools": [
            {
                "name": "ifs.order_status",
                "description": "查询订单状态",
                "inputSchema": {
                    "type": "object",
                    "properties": {"order_no": {"type": "string", "minLength": 4}},
                    "required": ["order_no"],
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": True},
            }
        ]
    },
}

CALL_OK = {
    "jsonrpc": "2.0",
    "id": "2",
    "result": {"content": [{"type": "text", "text": '{"ok": true, "data": {"status": "已审批"}}'}], "isError": False},
}


@pytest.fixture()
async def env(tmp_path):
    s = make_settings(
        db={"url": f"sqlite+aiosqlite:///{tmp_path / 'gw.db'}"},
        mcp={"upstreams": {"ifs": "http://up1"}, "rate_limit_per_min": 100},
    )
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()
    return s


def _hdr() -> dict:
    """auth.mode=disabled 下由该头注入身份（仅测试/本地）。"""
    return {"x-eap-user-id": "u_tester", "x-eap-data-scope": "warehouse=NB"}


async def _audits(app) -> list[AuditLog]:
    async with session_scope(app.state.sessionmaker) as s:
        return list((await s.execute(select(AuditLog).order_by(AuditLog.id))).scalars().all())


@respx.mock
async def test_invoke_forwards_and_audits(env):
    respx.post("http://up1/mcp").mock(
        side_effect=[
            httpx.Response(200, json=TOOLS_PAYLOAD),
            httpx.Response(200, json=CALL_OK),
        ]
    )
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/tools/ifs.order_status", json={"arguments": {"order_no": "PO1234"}}, headers=_hdr())

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["risk"] == "read"
    assert body["result"]["data"]["status"] == "已审批"

    rows = await _audits(app)
    assert len(rows) == 1
    assert rows[0].kind == "tool.call"
    assert rows[0].subject == "ifs.order_status"
    assert rows[0].outcome == "ok"


@respx.mock
async def test_bad_arguments_rejected_before_forwarding(env):
    route = respx.post("http://up1/mcp").mock(return_value=httpx.Response(200, json=TOOLS_PAYLOAD))
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post(
            "/v1/tools/ifs.order_status",
            json={"arguments": {"order_no": "PO1234", "x": 1}},
            headers=_hdr(),
        )

    # 契约里 422 = 参数/契约不满足（400 留给"请求本身非法"）
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "CONTRACT_VIOLATION"
    # 只发生了 tools/list 一次，**没有**把脏参数发给上游
    assert route.call_count == 1


@respx.mock
async def test_write_tool_is_blocked_and_audited(env):
    """写操作在审批流接入前必须拒绝执行，且留下审计。"""
    write_tools = {
        "jsonrpc": "2.0",
        "id": "1",
        "result": {
            "tools": [
                {
                    "name": "ifs.create_po",
                    "description": "创建采购单",
                    "inputSchema": {"type": "object", "properties": {}},
                    # 没有 readOnlyHint → fail-closed 视为 write
                }
            ]
        },
    }
    respx.post("http://up1/mcp").mock(return_value=httpx.Response(200, json=write_tools))
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/tools/ifs.create_po", json={"arguments": {}}, headers=_hdr())

    assert r.status_code == 409
    assert "审批" in r.json()["error"]["message"]

    rows = await _audits(app)
    assert [(x.kind, x.outcome) for x in rows] == [("tool.blocked", "denied")]


@respx.mock
async def test_unknown_tool_404(env):
    respx.post("http://up1/mcp").mock(return_value=httpx.Response(200, json=TOOLS_PAYLOAD))
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/tools/nope.nothing", json={"arguments": {}}, headers=_hdr())
    assert r.status_code == 404


@respx.mock
async def test_upstream_500_becomes_upstream_error(env):
    respx.post("http://up1/mcp").mock(
        side_effect=[
            httpx.Response(200, json=TOOLS_PAYLOAD),
            httpx.Response(500, text="boom"),
        ]
    )
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/v1/tools/ifs.order_status", json={"arguments": {"order_no": "PO1234"}}, headers=_hdr())
    assert r.status_code in (502, 503)
