"""MCP 广场：服务清单、在线探测、权限标注、元数据维护。"""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from eap.db import Base, build_engine
from eap.mcp_gateway.app import create_app
from eap.mcp_gateway.registry import clear_probe_cache
from tests.conftest import make_settings

TOOLS = {
    "jsonrpc": "2.0",
    "id": "1",
    "result": {
        "tools": [
            {
                "name": "ifs.order_status",
                "description": "查询订单状态",
                "inputSchema": {"type": "object", "properties": {"order_no": {"type": "string"}}},
                "annotations": {"readOnlyHint": True},
            }
        ]
    },
}
INIT = {"jsonrpc": "2.0", "id": "probe", "result": {"serverInfo": {"name": "ifs", "version": "9.9.9"}}}


def _upstream(request: httpx.Request) -> httpx.Response:
    method = json.loads(request.content).get("method")
    return httpx.Response(200, json=INIT if method == "initialize" else TOOLS)


@pytest.fixture(autouse=True)
def _fresh_probe_cache():
    """探测缓存是进程级的：同名的 up1 在多个用例里状态不同，必须清干净。"""
    clear_probe_cache()
    yield
    clear_probe_cache()


def _hdr() -> dict:
    return {"x-eap-user-id": "u_tester"}


@pytest.fixture()
async def env(tmp_path):
    s = make_settings(
        db={"url": f"sqlite+aiosqlite:///{tmp_path / 'mk.db'}"},
        mcp={"upstreams": {"ifs": "http://up1"}},
    )
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()
    return s


@respx.mock
async def test_market_lists_server_with_live_status(env):
    respx.post("http://up1/mcp").mock(side_effect=_upstream)
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/v1/mcp/servers", headers=_hdr())

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 1
    srv = body["items"][0]
    assert srv["name"] == "ifs"
    assert srv["display_name"] == "ifs"  # 没有元数据时用 name 兜底，广场不留白
    assert srv["status"] == "online"
    assert srv["version"] == "9.9.9"  # 版本来自真实探测
    assert srv["tool_count"] == 1
    assert srv["tools"][0]["callable"] is True


@respx.mock
async def test_offline_upstream_is_marked_offline(env):
    respx.post("http://up1/mcp").mock(side_effect=httpx.ConnectError("down"))
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        body = (await c.get("/v1/mcp/servers", headers=_hdr())).json()

    srv = body["items"][0]
    assert srv["status"] == "offline"
    assert srv["tool_count"] == 0


@respx.mock
async def test_metadata_can_be_maintained_and_disabled_hides_server(env):
    respx.post("http://up1/mcp").mock(side_effect=_upstream)
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        # 先访问一次让占位记录自动生成
        await c.get("/v1/mcp/servers", headers=_hdr())
        r = await c.patch(
            "/v1/mcp/servers/ifs",
            headers=_hdr(),
            json={"display_name": "IFS 采购系统", "category": "采购", "owner": "IT 中心"},
        )
        assert r.status_code == 200

        body = (await c.get("/v1/mcp/servers", headers=_hdr())).json()
        srv = body["items"][0]
        assert srv["display_name"] == "IFS 采购系统"
        assert srv["category"] == "采购"
        assert body["categories"] == ["采购"]

        # 停用后不再展示
        await c.patch("/v1/mcp/servers/ifs", headers=_hdr(), json={"enabled": False})
        body2 = (await c.get("/v1/mcp/servers", headers=_hdr())).json()
        assert body2["count"] == 0


@respx.mock
async def test_search_fields_present_in_tool_payload(env):
    """广场要给前端足够信息生成试用表单（schema 必须原样带出）。"""
    respx.post("http://up1/mcp").mock(side_effect=_upstream)
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        body = (await c.get("/v1/mcp/servers", headers=_hdr())).json()
    tool = body["items"][0]["tools"][0]
    assert tool["input_schema"]["properties"]["order_no"]["type"] == "string"
    assert tool["risk"] == "read"


@respx.mock
async def test_system_connections_publish_selected_tools_and_probe_safely(env):
    methods = []
    authorized = True

    def upstream(request):
        method = json.loads(request.content)["method"]
        methods.append(method)
        if not authorized:
            return httpx.Response(401)
        if method == "initialize":
            return httpx.Response(200, json=INIT)
        assert method == "tools/list", "a health check must never execute a tool"
        tools = [
            dict(TOOLS["result"]["tools"][0], name=f"ifs.{name}") for name in ("order_status", "pickup", "receive")
        ]
        return httpx.Response(200, json={"result": {"tools": tools}})

    respx.post("http://purchase/api/tools").mock(side_effect=upstream)
    respx.post("http://inventory/mcp").mock(return_value=httpx.Response(200, json=INIT))
    respx.post("http://up1/mcp").mock(side_effect=httpx.ConnectError("legacy endpoint offline"))
    system = {"name": "ifs_prod", "display_name": "IFS", "environment": "生产"}
    app = create_app(env)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t", headers=_hdr()) as c:
        assert (await c.put("/v1/admin/mcp/systems/ifs_prod", json=system)).status_code == 200
        for name, endpoint in [("purchase", "http://purchase/api/tools"), ("inventory", "http://inventory/mcp")]:
            created = await c.post(
                "/v1/admin/mcp/servers",
                json={
                    "name": name,
                    "display_name": name,
                    "system_name": "ifs_prod",
                    "endpoint_url": endpoint,
                    "published_tools": [],
                },
            )
            assert created.status_code == 200, created.text

        probe = (await c.post("/v1/admin/mcp/servers/purchase/test")).json()
        assert probe["ok"] and probe["tool_count"] == 3
        assert methods == ["initialize", "tools/list"]
        assert (await c.get("/v1/tools")).json()["items"] == []

        updated = await c.patch(
            "/v1/mcp/servers/purchase", json={"published_tools": ["ifs.order_status", "ifs.pickup"]}
        )
        assert updated.status_code == 200
        names = {item["name"] for item in (await c.get("/v1/tools")).json()["items"]}
        assert names == {"ifs.order_status", "ifs.pickup"}
        denied = await c.post("/v1/tools/ifs.receive", json={"arguments": {}})
        assert denied.status_code == 404

        market = (await c.get("/v1/mcp/servers")).json()
        assert set(item["name"] for item in market["items"] if item["system_name"] == "ifs_prod") == {
            "purchase",
            "inventory",
        }
        authorized = False
        failed = (await c.post("/v1/admin/mcp/servers/purchase/test")).json()
        assert not failed["ok"] and failed["auth_ok"] is False
        authorized = True
        recovered = (await c.post("/v1/admin/mcp/servers/purchase/test")).json()
        assert recovered["ok"]

        assert (await c.put("/v1/admin/mcp/systems/ifs_prod", json={**system, "enabled": False})).status_code == 200
        assert (await c.get("/v1/tools")).json()["items"] == []
        managed = (await c.get("/v1/mcp/servers?include_disabled=true")).json()["items"]
        assert [item["status"] for item in managed if item["system_name"] == "ifs_prod"] == ["disabled", "disabled"]
