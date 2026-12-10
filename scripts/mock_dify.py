"""假 Dify 服务：本地联调适配器，不需要真实 Dify / Docker。

用法：
    PYTHONPATH=src ./.venv/Scripts/python.exe -m uvicorn scripts.mock_dify:app \
        --host 127.0.0.1 --port 9300

然后：
    EAP_DIFY__API_BASE=http://127.0.0.1:9300/v1
    EAP_DIFY__API_KEY=app-mock-key
    EAP_DIFY__MODEL_VIA_GATEWAY=true

它会假装跑一个工作流：把 inputs 原样回显，并返回固定的 outputs / 用量。
目的是验证"平台 → MCP 网关 → Dify 适配器 → Dify API"这条链路的协议与错误映射，
**不能验证 Dify 自己的行为**（那必须以真 Dify 为准）。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("mock-dify")

APP_KEY = "app-mock-key"

app = FastAPI(title="mock-dify")


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.post("/v1/workflows/run")
async def run_workflow(request: Request, authorization: str = Header(default="")) -> JSONResponse:
    if authorization != f"Bearer {APP_KEY}":
        return JSONResponse({"code": "unauthorized", "message": "Access token is invalid"}, status_code=401)

    body = await request.json()
    inputs = body.get("inputs") or {}
    user = body.get("user", "")
    run_id = str(uuid.uuid4())
    started = time.time()

    log.info("workflow run user=%s inputs=%s", user, inputs)

    # 故意保留 150ms：让"耗时"字段有真实含义，避免测试里恒为 0
    await asyncio.sleep(0.15)

    # 模拟"工作流内部模型调用失败"的场景：inputs.__fail = true
    if str(inputs.get("__fail", "")).lower() in ("1", "true"):
        return JSONResponse(
            {
                "workflow_run_id": run_id,
                "task_id": run_id,
                "data": {
                    "id": run_id,
                    "status": "failed",
                    "error": "LLM node failed: upstream timeout",
                    "elapsed_time": 0.15,
                    "total_tokens": 0,
                    "outputs": None,
                },
            }
        )

    elapsed = round(time.time() - started, 3)
    return JSONResponse(
        {
            "workflow_run_id": run_id,
            "task_id": run_id,
            "data": {
                "id": run_id,
                "status": "succeeded",
                "outputs": {
                    "summary": f"已处理 {len(inputs)} 个输入",
                    "echo": inputs,
                    "user": user,
                },
                "elapsed_time": elapsed,
                "total_tokens": 123,
                "total_steps": 3,
                "created_at": int(started),
                "finished_at": int(started + elapsed),
            },
        }
    )


@app.post("/v1/chat-messages")
async def chat_messages(request: Request, authorization: str = Header(default="")) -> JSONResponse:
    """Dify 的对话型应用接口（我们的适配器目前不用，但保留以便将来扩展）。"""
    if authorization != f"Bearer {APP_KEY}":
        return JSONResponse({"code": "unauthorized"}, status_code=401)
    body = await request.json()
    return JSONResponse(
        {
            "event": "message",
            "message_id": str(uuid.uuid4()),
            "conversation_id": body.get("conversation_id") or str(uuid.uuid4()),
            "mode": "chat",
            "answer": f"假 Dify 回答：{body.get('query', '')}",
            "metadata": {"usage": {"total_tokens": 42}},
        }
    )
