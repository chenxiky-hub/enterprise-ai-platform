"""假 MCP 服务（需要 Bearer 鉴权）：验证"发布外部 MCP + 注入凭据"这条链路。

它模拟 IFS 那种场景：**不认平台用户的 JWT，只认自己发的 appKey**。

启动：
    PYTHONPATH=src .venv/Scripts/python.exe -m uvicorn scripts.mock_mcp_server:app --port 9101

它要求的凭据：Authorization: Bearer demo-ifs-key-9527
"""

from __future__ import annotations

import json
import os
from typing import Any

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

EXPECTED = os.environ.get("MOCK_MCP_TOKEN", "demo-ifs-key-9527")
VERSION = "2.4.1"

app = FastAPI(title="mock-ifs-mcp")

TOOLS = [
    {
        "name": "wms.stock_on_hand",
        "description": "查询某仓库某 SKU 的现有库存（模拟 IFS/WMS 侧自建 MCP 服务）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sku": {"type": "string", "description": "SKU 编码，如 SKU-1001"},
                "warehouse": {"type": "string", "description": "仓库编码，如 NB"},
            },
            "required": ["sku"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "title": "库存查询"},
    },
    {
        "name": "wms.stock_batch",
        "description": "批量查询多个 SKU 的库存（数组入参，用于验证数组类型）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "skus": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 2, "maxLength": 32},
                    "minItems": 1,
                    "maxItems": 50,
                    "description": "SKU 编码数组",
                },
                "warehouse": {"type": "string", "description": "仓库编码"},
            },
            "required": ["skus"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "title": "批量库存查询"},
    },
]


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}


@app.post("/mcp")
async def mcp(request: Request, authorization: str = Header(default="")) -> JSONResponse:
    body: dict[str, Any] = await request.json()
    method = body.get("method")
    req_id = body.get("id")

    # 与真实 IFS 实现保持一致：initialize / tools/list 不鉴权（供发现与探测），
    # 只有 tools/call 校验凭据，且失败时返回 HTTP 200 + JSON-RPC 错误码。
    if method == "tools/call" and authorization != f"Bearer {EXPECTED}":
        return JSONResponse(
            status_code=200,
            content={"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": "鉴权失败：API Key 无效"}},
        )

    if method == "initialize":
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"protocolVersion": "2025-06-18", "serverInfo": {"name": "mock-ifs", "version": VERSION}},
            }
        )

    if method == "tools/list":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})

    if method == "tools/call":
        params = body.get("params") or {}
        args = params.get("arguments") or {}
        if params.get("name") == "wms.stock_batch":
            skus = args.get("skus") or []
            payload = {
                "ok": True,
                "data": [
                    {"sku": s, "warehouse": args.get("warehouse") or "NB", "available": 10 + i * 7, "found": True}
                    for i, s in enumerate(skus)
                ],
            }
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                    },
                }
            )

        if params.get("name") != "wms.stock_on_hand":
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"message": "unknown tool"}})
        payload = {
            "ok": True,
            "data": {
                "sku": args.get("sku"),
                "warehouse": args.get("warehouse") or "NB",
                "on_hand": 128,
                "allocated": 30,
                "available": 98,
                "source": "mock-ifs-mcp",
            },
        }
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                },
            }
        )

    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"message": f"unsupported method {method}"}})
