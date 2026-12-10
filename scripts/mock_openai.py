"""本地假厂商：一个最小 OpenAI 兼容端点，用于"没有真 Key 也能验证真调用链路"。

它按 OpenAI 的 SSE 格式吐 chunk（含 reasoning_content 与 content），
因此能验证我们的解析、事件归约、落库、前端渲染是否真的工作。

启动：
    PYTHONPATH=src .venv/Scripts/python.exe -m uvicorn scripts.mock_openai:app --port 9100

然后在「模型设置」里加一个厂商：
    Base URL  http://127.0.0.1:9100/v1
    API Key   随便填（如 sk-mock）

**它只在本地用，不参与生产。** 回的内容带明显标记，不会被误当成真模型输出。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI(title="mock-openai")


def _chunk(delta: dict, finish: str | None = None) -> str:
    body = {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "mock-model",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(body, ensure_ascii=False)}\n\n"


@app.post("/v1/chat/completions")
async def chat(request: Request) -> StreamingResponse:
    body = await request.json()
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer ") or auth == "Bearer ":
        # 模拟真实厂商的鉴权失败，用来验证错误路径
        return StreamingResponse(
            iter([json.dumps({"error": {"message": "invalid api key"}})]),
            status_code=401,
            media_type="application/json",
        )

    user_text = ""
    for m in reversed(body.get("messages") or []):
        if m.get("role") == "user":
            user_text = m.get("content") or ""
            break
    model = body.get("model", "mock-model")

    async def gen() -> AsyncIterator[str]:
        yield _chunk({"role": "assistant"})
        # 1) 推理增量
        for piece in ("我先把问题拆开，", "再确认要查哪个系统。"):
            await asyncio.sleep(0.02)
            yield _chunk({"reasoning_content": piece})
        # 2) 正文增量
        answer = f"[假厂商回答] 收到「{user_text}」，模型 {model}。这条内容由本地 mock 端点生成。"
        for i in range(0, len(answer), 12):
            await asyncio.sleep(0.02)
            yield _chunk({"content": answer[i : i + 12]})
        yield _chunk({}, finish="stop")
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")
