"""Anthropic Messages 协议翻译：纯函数，不依赖网络。

重点覆盖两个最容易错的地方：
  1. tool_use / tool_result 与 OpenAI tool_calls / role=tool 的对应关系
  2. stop_reason 的映射（tool_use 必须优先于 end_turn，否则客户端不会执行工具）
"""

from __future__ import annotations

from eap.platform_gateway.anthropic_compat import (
    AnthropicMessage,
    AnthropicTool,
    MessagesIn,
    _stop_reason,
    _system_text,
    _to_openai_messages,
    _to_openai_tools,
)


def test_system_string_and_blocks():
    assert _system_text("你是助手") == "你是助手"
    assert _system_text([{"type": "text", "text": "A"}, {"type": "text", "text": "B"}]) == "A\nB"
    assert _system_text(None) == ""


def test_plain_string_messages_pass_through():
    body = MessagesIn(
        model="m",
        messages=[
            AnthropicMessage(role="user", content="你好"),
            AnthropicMessage(role="assistant", content="你好，有什么可以帮你"),
            AnthropicMessage(role="user", content="查订单"),
        ],
    )
    out = _to_openai_messages(body)
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[0]["content"] == "你好"


def test_text_blocks_are_joined():
    body = MessagesIn(
        model="m",
        messages=[
            AnthropicMessage(
                role="user",
                content=[{"type": "text", "text": "第一句"}, {"type": "text", "text": "第二句"}],
            )
        ],
    )
    out = _to_openai_messages(body)
    assert out[0]["content"] == "第一句\n第二句"


def test_assistant_tool_use_becomes_tool_calls():
    body = MessagesIn(
        model="m",
        messages=[
            AnthropicMessage(role="user", content="查天气"),
            AnthropicMessage(
                role="assistant",
                content=[{"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "北京"}}],
            ),
        ],
    )
    out = _to_openai_messages(body)
    assistant = out[-1]
    assert assistant["role"] == "assistant"
    assert assistant["tool_calls"][0]["id"] == "toolu_1"
    assert assistant["tool_calls"][0]["function"]["name"] == "get_weather"
    assert '"city"' in assistant["tool_calls"][0]["function"]["arguments"]


def test_tool_result_becomes_role_tool():
    """tool_result 必须变成独立的 role=tool 消息，否则 OpenAI 侧不认。"""
    body = MessagesIn(
        model="m",
        messages=[
            AnthropicMessage(role="user", content="查天气"),
            AnthropicMessage(
                role="assistant",
                content=[{"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {}}],
            ),
            AnthropicMessage(
                role="user",
                content=[{"type": "tool_result", "tool_use_id": "toolu_1", "content": "晴，26℃"}],
            ),
        ],
    )
    out = _to_openai_messages(body)
    tool_msg = next(m for m in out if m["role"] == "tool")
    assert tool_msg["tool_call_id"] == "toolu_1"
    assert tool_msg["content"] == "晴，26℃"


def test_tool_result_list_content_is_flattened():
    body = MessagesIn(
        model="m",
        messages=[
            AnthropicMessage(
                role="user",
                content=[
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "content": [{"type": "text", "text": "行1"}, {"type": "text", "text": "行2"}],
                    }
                ],
            )
        ],
    )
    out = _to_openai_messages(body)
    assert out[0]["content"] == "行1\n行2"


def test_tools_schema_conversion():
    tools = [
        AnthropicTool(
            name="get_weather",
            description="查天气",
            input_schema={"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
        )
    ]
    out = _to_openai_tools(tools)
    assert out[0]["type"] == "function"
    assert out[0]["function"]["name"] == "get_weather"
    assert out[0]["function"]["parameters"]["required"] == ["city"]


def test_tools_empty_returns_none():
    assert _to_openai_tools(None) is None
    assert _to_openai_tools([]) is None


def test_stop_reason_priority():
    # 有工具调用就必须是 tool_use，否则客户端不会去执行工具
    assert _stop_reason("stop", True) == "tool_use"
    assert _stop_reason("length", False) == "max_tokens"
    assert _stop_reason("stop", False) == "end_turn"
    assert _stop_reason(None, False) == "end_turn"
