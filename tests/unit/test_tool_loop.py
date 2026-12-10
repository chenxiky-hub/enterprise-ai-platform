"""工具编排循环：模型 → 工具 → 模型。

三个必须成立的语义：
  1. 发给模型的工具名必须合法（不能带点）
  2. 工具结果要回填成 role=tool 消息，模型才能接着回答
  3. 工具执行必须经 MCP 网关（这里用 fake toolbox 代替网络）
"""

from __future__ import annotations

import pytest

from eap.chat.models import ModelRegistry
from eap.chat.provider import Chunk
from eap.chat.service import ChatService
from eap.chat.toolbox import build_openai_tools, to_openai_name
from eap.db import Base, build_engine, build_sessionmaker
from tests.conftest import make_settings

MCP_TOOL = {
    "name": "ifs.order_status",
    "description": "查询订单状态",
    "input_schema": {
        "type": "object",
        "properties": {"order_no": {"type": "string"}},
        "required": ["order_no"],
    },
    "risk": "read",
    "upstream": "ifs",
}


class FakeProvider:
    name = "openai"

    def __init__(self) -> None:
        self.rounds: list[list[str]] = []
        self.tool_payloads: list[list[dict] | None] = []

    async def stream(self, *, messages, model, tools=None):
        self.rounds.append([m["role"] for m in messages])
        self.tool_payloads.append(tools)
        if len(self.rounds) == 1:
            yield Chunk(
                kind="tool_call",
                tool_name="ifs__order_status",
                tool_args={"order_no": "PO202403210003"},
                tool_call_id="call_1",
            )
        else:
            yield Chunk(kind="text", text="订单 PO202403210003 已审批。")


# ---------------- 名称与 schema 转换 ----------------
def test_mcp_name_is_sanitized_for_openai():
    assert to_openai_name("ifs.order_status") == "ifs__order_status"
    # OpenAI 函数名只允许字母数字下划线横线
    assert "." not in to_openai_name("srm.po_create")


def test_build_openai_tools_nests_schema_and_keeps_reverse_map():
    tools, name_map = build_openai_tools([MCP_TOOL])
    assert tools[0]["type"] == "function"
    assert tools[0]["function"]["name"] == "ifs__order_status"
    assert tools[0]["function"]["parameters"]["required"] == ["order_no"]  # inputSchema → parameters
    assert name_map["ifs__order_status"] == "ifs.order_status"


# ---------------- 循环 ----------------
@pytest.fixture()
async def service(tmp_path, monkeypatch):
    s = make_settings(
        db={"url": f"sqlite+aiosqlite:///{tmp_path / 'loop.db'}"},
        chat={
            "provider": "replay",
            "tools_enabled": True,
            "tool_gateway_url": "http://gw",
            "max_tool_rounds": 3,
        },
    )
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    provider = FakeProvider()
    monkeypatch.setattr("eap.chat.service.build_provider_for", lambda _s, _v: provider)

    async def fake_specs(self, authorization):
        assert authorization == "Bearer token"
        return [MCP_TOOL]

    invoked: list[tuple[str, dict]] = []

    async def fake_invoke(self, mcp_name, arguments, authorization, *, session_id="", run_id=""):
        invoked.append((mcp_name, arguments))
        return {"ok": True, "result": {"data": {"status": "已审批"}}, "elapsed_ms": 12.5}

    monkeypatch.setattr("eap.chat.toolbox.ToolBox.specs", fake_specs)
    monkeypatch.setattr("eap.chat.toolbox.ToolBox.invoke", fake_invoke)

    svc = ChatService(build_sessionmaker(engine), s)
    return svc, s, provider, invoked


async def test_loop_executes_tool_then_answers(service):
    svc, s, provider, invoked = service
    registry = ModelRegistry(s)

    events = [
        e
        async for e in svc.stream(
            user_id="u1",
            session_id=None,
            content="查一下 PO202403210003",
            model=None,
            registry=registry,
            authorization="Bearer token",
        )
    ]
    kinds = [e.type.value for e in events]

    assert "tool_call" in kinds and "tool_result" in kinds
    # 工具名在事件里必须还原成 MCP 原名（前端/审计看到的是真名）
    call_ev = next(e for e in events if e.type.value == "tool_call")
    assert call_ev.data["tool"] == "ifs.order_status"
    assert call_ev.data["args"] == {"order_no": "PO202403210003"}

    result_ev = next(e for e in events if e.type.value == "tool_result")
    assert result_ev.data["ok"] is True
    assert result_ev.data["elapsed_ms"] == 12.5

    # 网关收到的是真名和真参数
    assert invoked == [("ifs.order_status", {"order_no": "PO202403210003"})]

    # 第一轮带工具且名合法；第二轮带上了 role=tool 的回填
    assert provider.tool_payloads[0][0]["function"]["name"] == "ifs__order_status"
    assert "tool" in provider.rounds[1]

    assert kinds[-1] == "done"
    assert events[-1].data["message"] == "订单 PO202403210003 已审批。"


async def test_no_tools_when_disabled(monkeypatch, tmp_path):
    """关掉 tools_enabled 时不拉工具、不带 tools 参数（纯聊天）。"""
    s = make_settings(
        db={"url": f"sqlite+aiosqlite:///{tmp_path / 'loop2.db'}"},
        chat={"provider": "replay", "tools_enabled": False},
    )
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    provider = FakeProvider()
    monkeypatch.setattr("eap.chat.service.build_provider_for", lambda _s, _v: provider)

    svc = ChatService(build_sessionmaker(engine), s)
    _ = [
        e
        async for e in svc.stream(
            user_id="u1",
            session_id=None,
            content="hi",
            model=None,
            registry=ModelRegistry(s),
            authorization="Bearer t",
        )
    ]
    assert provider.tool_payloads[0] is None
