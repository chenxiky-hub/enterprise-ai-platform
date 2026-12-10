"""MCP 网关的规则测试：参数校验、风险 fail-closed、上游故障隔离。"""

from __future__ import annotations

import httpx
import pytest
import respx

from eap.errors import ContractViolation
from eap.mcp_gateway.registry import ToolRegistry, UpstreamConfig
from eap.mcp_gateway.validator import validate_arguments

SCHEMA = {
    "type": "object",
    "properties": {"order_no": {"type": "string", "minLength": 4, "maxLength": 32}},
    "required": ["order_no"],
    "additionalProperties": False,
}


# ---------------- 参数校验 ----------------
def test_valid_arguments_pass():
    validate_arguments(SCHEMA, {"order_no": "PO202403210003"}, "ifs.order_status")


def test_missing_required_rejected():
    with pytest.raises(ContractViolation) as ei:
        validate_arguments(SCHEMA, {}, "ifs.order_status")
    assert "required" in ei.value.message


def test_extra_property_rejected():
    """模型最爱偷偷加字段（admin=true 之类），必须拦住。"""
    with pytest.raises(ContractViolation) as ei:
        validate_arguments(SCHEMA, {"order_no": "PO1234", "admin": True}, "ifs.order_status")
    assert "Additional properties" in ei.value.message


def test_wrong_type_rejected():
    with pytest.raises(ContractViolation):
        validate_arguments(SCHEMA, {"order_no": 1234}, "ifs.order_status")


def test_no_schema_skips_validation():
    validate_arguments(None, {"anything": 1}, "x.y")


# ---------------- 风险等级 ----------------
def _tools_payload(*tools: dict) -> dict:
    return {"jsonrpc": "2.0", "id": "1", "result": {"tools": list(tools)}}


@respx.mock
@pytest.mark.asyncio
async def test_read_only_hint_maps_to_read():
    respx.post("http://up1/mcp").mock(
        return_value=httpx.Response(
            200,
            json=_tools_payload(
                {"name": "ifs.a", "inputSchema": {}, "annotations": {"readOnlyHint": True}},
            ),
        )
    )
    reg = ToolRegistry()
    ups = [UpstreamConfig(name="ifs", base_url="http://up1")]
    tools = await reg.list(ups, "Bearer t")
    assert [(t.name, t.risk) for t in tools] == [("ifs.a", "read")]


@respx.mock
@pytest.mark.asyncio
async def test_missing_annotations_defaults_to_write():
    """fail-closed：没声明只读的工具一律按写处理，宁可多要审批。"""
    respx.post("http://up1/mcp").mock(
        return_value=httpx.Response(200, json=_tools_payload({"name": "ifs.b", "inputSchema": {}}))
    )
    reg = ToolRegistry()
    ups = [UpstreamConfig(name="ifs", base_url="http://up1")]
    tools = await reg.list(ups, "Bearer t")
    assert tools[0].risk == "write"


@respx.mock
@pytest.mark.asyncio
async def test_one_upstream_down_does_not_break_others():
    """一个下游挂了，其余工具照常可用——否则单点抖动等于全平台无工具。"""
    respx.post("http://up1/mcp").mock(
        return_value=httpx.Response(200, json=_tools_payload({"name": "ifs.a", "annotations": {"readOnlyHint": True}}))
    )
    respx.post("http://up2/mcp").mock(side_effect=httpx.ConnectError("boom"))
    reg = ToolRegistry()
    ups = [UpstreamConfig(name="ifs", base_url="http://up1"), UpstreamConfig(name="srm", base_url="http://up2")]
    tools = await reg.list(ups, "Bearer t")
    assert [t.name for t in tools] == ["ifs.a"]


@respx.mock
@pytest.mark.asyncio
async def test_cache_is_used_but_fresh_bypasses_it():
    route = respx.post("http://up1/mcp")
    route.mock(return_value=httpx.Response(200, json=_tools_payload({"name": "ifs.a"})))

    reg = ToolRegistry(ttl_s=60)
    ups = [UpstreamConfig(name="ifs", base_url="http://up1")]
    await reg.list(ups, "Bearer t")
    await reg.list(ups, "Bearer t")
    assert route.call_count == 1  # 命中缓存

    await reg.find(ups, "ifs.a", "Bearer t")  # find 内部总是强制刷新
    assert route.call_count == 2  # 执行前强制回源，拿新鲜风险等级
