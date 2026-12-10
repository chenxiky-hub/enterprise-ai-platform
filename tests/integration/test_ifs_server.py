from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from eap.servers.ifs.app import create_app
from eap.servers.ifs.client import FixtureIFSClient
from tests.conftest import make_settings


def _app():
    settings = make_settings(environment="test")
    app = create_app(settings)
    app.state.ifs_client = FixtureIFSClient(environment="test")
    return app


async def _call(c, method, params=None, headers=None):
    return await c.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers=headers or {"x-eap-user-id": "u1"},
    )


async def test_tools_list():
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as c:
        r = await _call(c, "tools/list")
    body = r.json()
    assert r.status_code == 200
    assert [t["name"] for t in body["result"]["tools"]] == ["ifs.order_status"]


async def test_tools_call_ok():
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as c:
        r = await _call(c, "tools/call", {"name": "ifs.order_status", "arguments": {"order_no": "PO202403210003"}})
    payload = __import__("json").loads(r.json()["result"]["content"][0]["text"])
    assert payload["ok"] is True
    assert payload["data"]["status"] == "已审批"


async def test_unknown_order_returns_ok_false_not_500():
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as c:
        r = await _call(c, "tools/call", {"name": "ifs.order_status", "arguments": {"order_no": "PO000000000000"}})
    assert r.status_code == 200
    payload = __import__("json").loads(r.json()["result"]["content"][0]["text"])
    assert payload["ok"] is False


async def test_data_scope_blocks_cross_warehouse():
    """数据权限：只允许 NB 仓，查 SZ 仓的单必须被拒。"""
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as c:
        r = await _call(
            c,
            "tools/call",
            {"name": "ifs.order_status", "arguments": {"order_no": "PR202403210001"}},
            headers={"x-eap-user-id": "u1", "x-eap-data-scope": "warehouse=NB"},
        )
    payload = __import__("json").loads(r.json()["result"]["content"][0]["text"])
    assert payload["ok"] is False
    assert "数据范围" in payload["error"]


async def test_unknown_tool_rejected():
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as c:
        r = await _call(c, "tools/call", {"name": "ifs.drop_table", "arguments": {}})
    assert r.json()["error"]["code"] == -32601


async def test_metrics_endpoint_exposed():
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as c:
        r = await c.get("/metrics")
    assert r.status_code == 200
    assert "eap_requests_total" in r.text
