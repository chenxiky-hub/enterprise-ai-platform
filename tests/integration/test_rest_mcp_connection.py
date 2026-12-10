"""Configurable GET tools share MCP publication, authorization, and invocation."""

from __future__ import annotations

import json

import httpx
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from eap.db import Base
from eap.db.models import AuditLog
from eap.flows.executors import build_executors
from eap.flows.runner import RunContext
from eap.mcp_gateway.app import create_app
from eap.security import Identity, get_identity
from tests.conftest import make_settings


@respx.mock
async def test_rest_connection_trial_publish_and_call():
    api = "/v1/admin/mcp/servers"
    connection = "/v1/mcp/servers/oms_orders"
    invoke = "/v1/tools/oms.order_status"
    arguments = {"arguments": {"order_no": "PO/A & B", "history": False}}
    definition = {
        "name": "oms_orders",
        "display_name": "OMS 订单查询",
        "system_name": "oms",
        "transport": "rest",
        "endpoint_url": "https://oms.example.test/api/orders",
        "auth_type": "bearer",
        "auth_secret": "oms-test-credential",
        "published_tools": ["oms.order_status"],
        "rest_tool": {
            "name": "oms.order_status",
            "description": "按订单编号查询订单状态",
            "health_path": "/health",
            "response_path": "data.status",
            "parameters": [
                {"name": "order_no", "query_name": "orderId", "required": True},
                {"name": "history", "type": "boolean"},
            ],
        },
    }
    app = create_app(
        make_settings(
            mcp={"upstreams": {}, "rest_allowed_origins": ["https://oms.example.test"]},
            chat={"tool_gateway_url": "http://mcp-gateway.test"},
            security={"secret_key": "integration-tests-only-secret-for-rest-tools"},
        )
    )
    try:
        async with app.state.engine.begin() as db:
            await db.run_sync(Base.metadata.create_all)
        health = respx.get("https://oms.example.test/health").mock(return_value=httpx.Response(204))

        def upstream(request):
            assert dict(request.url.params) == {"orderId": "PO/A & B", "history": "false"}
            assert request.headers["authorization"] == "Bearer oms-test-credential"
            assert "x-eap-user-id" not in request.headers
            return httpx.Response(200, json={"data": {"status": "已发货", "internal_field": "private"}})

        orders = respx.get(url__regex=r"^https://oms\.example\.test/api/orders\?").mock(side_effect=upstream)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test", headers={"x-eap-user-id": "tester"}
        ) as client:
            system = await client.put("/v1/admin/mcp/systems/oms", json={"name": "oms", "display_name": "OMS"})
            assert system.status_code == 200
            bad_origin = await client.post(api, json={**definition, "endpoint_url": "https://other.test/orders"})
            assert bad_origin.status_code == 400
            wrong_method = {"method": "POST", **definition["rest_tool"]}
            assert (await client.post(api, json={**definition, "rest_tool": wrong_method})).status_code == 422
            created = await client.post(api, json=definition)
            assert created.status_code == 200, created.text
            details = (await client.get(f"{api}/oms_orders")).json()
            assert "auth_secret" not in details and details["published_tools"] == []

            probed = await client.post(f"{api}/oms_orders/test")
            assert probed.json()["status"] == "online"
            assert probed.json()["tools"][0]["name"] == "oms.order_status"
            assert health.call_count == 1 and orders.call_count == 0
            assert (await client.post(invoke, json=arguments)).status_code == 404
            assert (await client.post(f"{api}/oms_orders/trial", json={"arguments": {}})).status_code == 422
            assert orders.call_count == 0
            trial = await client.post(f"{api}/oms_orders/trial", json=arguments)
            assert trial.json()["result"] == {"ok": True, "data": "已发货"}
            assert (await client.patch(connection, json={"published_tools": ["oms.order_status"]})).status_code == 200
            visible = (await client.get("/v1/tools")).json()["items"][0]
            assert visible["name"] == "oms.order_status" and visible["risk"] == "read"

            app.dependency_overrides[get_identity] = lambda: Identity(user_id="unprivileged")
            try:
                assert (await client.post(invoke, json=arguments)).status_code == 403
                assert (await client.post(f"{api}/oms_orders/trial", json=arguments)).status_code == 403
                assert orders.call_count == 1
            finally:
                app.dependency_overrides.clear()

            async def gateway(request):
                result = await client.post(invoke, json=json.loads(request.content))
                return httpx.Response(result.status_code, json=result.json())

            respx.post("http://mcp-gateway.test/v1/tools/oms.order_status").mock(side_effect=gateway)
            run_context = RunContext(run_id="flow-test", trace_id="trace-test", user_id="tester", authorization="")
            node = {
                "id": "query",
                "type": "tool",
                "config": {"tool": "oms.order_status", "args": arguments["arguments"]},
            }
            executors = build_executors(app.state.settings, app.state.sessionmaker)
            result = await executors["tool"](node, {}, {}, run_context)
            assert result == {"ok": True, "data": "已发货", "tool": "oms.order_status"}
            assert orders.call_count == 2
            orders.mock(return_value=httpx.Response(302, headers={"Location": "https://other.test/private"}))
            assert (await client.post(invoke, json=arguments)).status_code == 502
            edited = await client.patch(connection, json={"rest_tool": {**definition["rest_tool"], "health_path": ""}})
            assert edited.json()["published_tools"] == []
            assert (await client.post(invoke, json=arguments)).status_code == 404
            assert (await client.post(f"{api}/oms_orders/test")).json()["status"] == "unknown"

        async with app.state.sessionmaker() as db:
            audits = (await db.scalars(select(AuditLog))).all()
        assert any(a.kind == "tool.trial" and a.outcome == "ok" for a in audits)
        assert any(a.kind == "tool.call" and a.outcome == "error" for a in audits)
        assert any(a.kind == "tool.call" and a.run_id == "flow-test" and a.outcome == "ok" for a in audits)
    finally:
        await app.state.engine.dispose()
