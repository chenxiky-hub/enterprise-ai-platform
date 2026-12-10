"""provider 选路：**配了 Key 就必须真调**，不能静默回放。

这条规则是踩坑换来的：以前 provider=replay 是全局开关，
用户在界面上配好 Key 仍然走回放，表现为"配了没反应"。
"""

from __future__ import annotations

import httpx
import pytest
import respx

from eap.chat.models import Vendor
from eap.chat.provider import GatewayChatProvider, ReplayProvider, build_provider_for
from eap.errors import InvalidRequest
from eap.settings import Settings

VENDOR = Vendor(name="mock", base_url="http://127.0.0.1:9100/v1", api_key="sk-mock")
NO_KEY = Vendor(name="nokey", base_url="http://127.0.0.1:9100/v1", api_key="")
CHAT = {
    "vendors": {"mock": {"base_url": "http://127.0.0.1:9100/v1", "api_key": "sk-mock"}},
    "models": [{"id": "m", "vendor": "mock", "model": "m"}],
}


def _s(provider: str, env: str = "local") -> Settings:
    return Settings(environment=env, chat={**CHAT, "provider": provider})


def test_auto_with_key_calls_real_provider():
    p = build_provider_for(_s("auto"), VENDOR)
    assert isinstance(p, GatewayChatProvider)


def test_auto_without_key_replays_locally():
    p = build_provider_for(_s("auto"), NO_KEY)
    assert isinstance(p, ReplayProvider)


def test_explicit_replay_wins_even_with_key():
    p = build_provider_for(_s("replay"), VENDOR)
    assert isinstance(p, ReplayProvider)


def test_openai_mode_without_key_is_an_error():
    with pytest.raises(InvalidRequest, match="未配置 API Key"):
        build_provider_for(_s("openai"), NO_KEY)


def test_prod_never_silently_replays():
    """生产环境没 Key 必须报错，否则用户以为在用真模型。

    这里用 model_construct 绕过其余生产校验（那些由 test_settings 覆盖），
    只测 build_provider_for 这一条分支。
    """
    from eap.settings import ChatSettings

    prod = Settings.model_construct(environment="prod", chat=ChatSettings(provider="auto", **CHAT))
    with pytest.raises(InvalidRequest, match="未配置 API Key"):
        build_provider_for(prod, NO_KEY)


# ---------------- SSE 解析 ----------------

FAKE_SSE = [
    'data: {"choices":[{"delta":{"role":"assistant"}}]}',
    'data: {"choices":[{"delta":{"reasoning_content":"先想一下"}}]}',
    'data: {"choices":[{"delta":{"content":"你好"}}]}',
    'data: {"choices":[{"delta":{"content":"，世界"}}]}',
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
    "data: [DONE]",
]


@pytest.mark.asyncio
async def test_parses_reasoning_and_content_stream():
    body = "\n\n".join(FAKE_SSE) + "\n\n"
    with respx.mock:
        respx.post("http://127.0.0.1:9100/v1/chat/completions").mock(
            return_value=httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
        )
        provider = GatewayChatProvider("http://127.0.0.1:9100/v1", "sk-mock", 0.3, 128, timeout_s=5)
        chunks = [c async for c in provider.stream(messages=[{"role": "user", "content": "hi"}], model="m")]

    assert [c.kind for c in chunks] == ["reasoning", "text", "text"]
    assert chunks[0].text == "先想一下"
    assert "".join(c.text for c in chunks if c.kind == "text") == "你好，世界"


@pytest.mark.asyncio
async def test_401_is_reported_not_swallowed():
    with respx.mock:
        respx.post("http://127.0.0.1:9100/v1/chat/completions").mock(
            return_value=httpx.Response(401, json={"error": {"message": "invalid api key"}})
        )
        provider = GatewayChatProvider("http://127.0.0.1:9100/v1", "bad", 0.3, 128, timeout_s=5)
        with pytest.raises(Exception) as ei:
            [c async for c in provider.stream(messages=[{"role": "user", "content": "hi"}], model="m")]
    assert "401" in str(ei.value)


TOOL_SSE = [
    'data: {"choices":[{"delta":{"role":"assistant"}}]}',
    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_abc","type":"function",'
    '"function":{"name":"ifs__order_status","arguments":""}}]}}]}',
    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\\"order_no\\":"}}]}}]}',
    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"PO202403210003\\"}"}}]}}]}',
    'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}',
    "data: [DONE]",
]


@pytest.mark.asyncio
async def test_accumulates_streamed_tool_call_arguments():
    """参数是分片到达的，必须拼完整再解析——否则永远是空 {}。"""
    body = "\n\n".join(TOOL_SSE) + "\n\n"
    with respx.mock:
        respx.post("http://127.0.0.1:9100/v1/chat/completions").mock(
            return_value=httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
        )
        provider = GatewayChatProvider("http://127.0.0.1:9100/v1", "sk-mock", 0.3, 128, timeout_s=5)
        chunks = [
            c
            async for c in provider.stream(
                messages=[{"role": "user", "content": "查 PO202403210003"}],
                model="m",
                tools=[{"type": "function", "function": {"name": "ifs__order_status", "parameters": {}}}],
            )
        ]

    calls = [c for c in chunks if c.kind == "tool_call"]
    assert len(calls) == 1
    assert calls[0].tool_name == "ifs__order_status"
    assert calls[0].tool_args == {"order_no": "PO202403210003"}
    assert calls[0].tool_call_id == "call_abc"


@pytest.mark.asyncio
async def test_tools_are_sent_to_upstream():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        captured.update(_json.loads(request.content))
        return httpx.Response(200, text="data: [DONE]\n\n", headers={"content-type": "text/event-stream"})

    with respx.mock:
        respx.post("http://127.0.0.1:9100/v1/chat/completions").mock(side_effect=handler)
        provider = GatewayChatProvider("http://127.0.0.1:9100/v1", "sk-mock", 0.3, 128, timeout_s=5)
        _ = [
            c
            async for c in provider.stream(
                messages=[{"role": "user", "content": "hi"}],
                model="m",
                tools=[{"type": "function", "function": {"name": "f", "parameters": {}}}],
            )
        ]

    assert captured["tools"][0]["function"]["name"] == "f"
    assert captured["tool_choice"] == "auto"
