from __future__ import annotations

import httpx
import pytest
from scripts.loadtest import chat_result, login


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ("event: message_start\ndata: {}\n\nevent: done\ndata: {}\n\n", ""),
        ("event: error\ndata: {}\n\n", "SSE error"),
        ("event: text_delta\ndata: {}\n\n", "SSE 提前结束"),
    ],
)
async def test_chat_result_checks_sse_terminal_event(events: str, expected: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "target.test"
        assert request.headers["Authorization"] == "Bearer test"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=events)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert await chat_result(client, "https://target.test", {"Authorization": "Bearer test"}) == expected


async def test_login_uses_explicit_token_without_account_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EAP_LOADTEST_TOKEN", "test-token")

    def unexpected_request(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"Unexpected request: {request.url.path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected_request)) as client:
        assert await login(client, "https://target.test") == "test-token"
