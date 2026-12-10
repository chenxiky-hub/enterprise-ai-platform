"""Dify MCP Server：一个工作流 = 一个工具。

两种模式：
  * **目录模式**（推荐）：启动时从平台目录接口拉应用清单，每个已发布工作流
    暴露成一个工具 `dify.<slug>`，入参 schema 来自 Dify 的 /parameters。
  * **单应用模式**（兼容老部署）：没有目录配置时，只暴露 `dify.workflow_run`。

为什么目录模式要在"取工具清单时"拉、并做短缓存：
  工具清单是模型每次对话都要的，不能每次都打平台接口；
  但缓存太久会导致"Dify 刚发布的工作流这边看不见"。60 秒是两者的平衡点。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
from fastapi import FastAPI, Request

from eap.app_factory import create_service_app
from eap.contracts import AuditEvent, RunContext, rpc_err, rpc_ok, rpc_tool_result
from eap.errors import UpstreamError, UpstreamUnavailable
from eap.observability import emit_audit
from eap.servers.dify.client import DifyClient, build_dify_client
from eap.settings import Settings, get_settings

log = logging.getLogger(__name__)

SERVICE = "mcp-server-dify"
router = None  # 由 create_app 里注册，避免循环导入

TOOL_WORKFLOW_RUN = {
    "name": "dify.workflow_run",
    "description": "运行一个已发布的 Dify 工作流并返回结果。",
    "annotations": {"readOnlyHint": True},
    "inputSchema": {
        "type": "object",
        "properties": {
            "workflow": {"type": "string", "description": "工作流名称；省略则用默认工作流"},
            "inputs": {"type": "object", "description": "工作流输入变量（键名须与工作流一致）"},
        },
        "required": ["inputs"],
    },
}

CATALOG_TTL_S = 60.0
_catalog_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])


async def load_catalog(settings: Settings, *, force: bool = False) -> list[dict[str, Any]]:
    """从平台目录接口取应用清单（带 60 秒缓存）。失败返回上次成功的结果。"""
    global _catalog_cache
    url = settings.dify.catalog_url
    if not url:
        return []

    now = time.monotonic()
    ts, cached = _catalog_cache
    if not force and cached and now - ts < CATALOG_TTL_S:
        return cached

    headers = {}
    if settings.dify.catalog_token:
        headers["x-eap-catalog-token"] = settings.dify.catalog_token

    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(url, headers=headers)
        if r.status_code != 200:
            log.warning("取 Dify 目录失败：HTTP %s", r.status_code)
            return cached
        items = (r.json() or {}).get("items") or []
    except Exception as exc:
        log.warning("取 Dify 目录异常：%s（沿用上次结果）", type(exc).__name__)
        return cached

    _catalog_cache = (now, items)
    return items


def _tool_from_app(app: dict[str, Any]) -> dict[str, Any]:
    name = app.get("name") or ""
    schema = app.get("input_schema") or {}
    has_props = bool((schema or {}).get("properties"))
    desc = f"运行 Dify 工作流「{name}」并返回结果。"
    if has_props:
        params = "、".join(f"{k}（{v.get('description', '')}）" for k, v in schema["properties"].items())
        desc += f" 该工作流的输入变量：{params}。"
    else:
        desc += " 该工作流不需要输入变量。"
    # MCP 标准字段是 inputSchema；readOnlyHint 不写会被网关按 fail-closed 当写操作拦下
    return {
        "name": app["tool_name"],
        "description": desc,
        "inputSchema": schema if has_props else {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    }


async def tool_list(settings: Settings, client: DifyClient | None = None) -> list[dict[str, Any]]:
    # 未配置 Dify：不给工具（调用必然失败，模型会反复试并编造理由）
    if getattr(client, "mode", "") == "unconfigured" and settings.is_prod:
        return []
    apps = await load_catalog(settings)
    if apps:
        return [_tool_from_app(a) for a in apps]

    # 兼容：没有目录就用单应用模式。仍然去 Dify 读真实入参，
    # 否则模型只能猜参数名（历史上猜出过 order_id，工作流要的是 po）。
    tool = dict(TOOL_WORKFLOW_RUN)
    getter = getattr(client, "parameters", None)
    if getter is not None:
        try:
            params = await getter()
            from eap.dify_catalog import schema_from_parameters

            schema = schema_from_parameters(params)
            if schema.get("properties"):
                vars_desc = "、".join(f"{k}（{v.get('description', '')}）" for k, v in schema["properties"].items())
                tool["inputSchema"] = schema
                tool["description"] = (
                    f"运行一个已发布的 Dify 工作流并返回结果。该工作流的输入变量：{vars_desc}。"
                    "工作流名可省略，默认使用平台配置的工作流。"
                )
        except Exception as exc:
            log.info("单应用模式读入参失败，退回通用描述：%s", type(exc).__name__)
    return [tool]


async def mcp(request: Request) -> dict:
    body = await request.json()
    method, req_id = body.get("method"), body.get("id")
    ctx = RunContext.from_headers(
        {k.lower(): v for k, v in request.headers.items()},
        trace_id=getattr(request.state, "trace_id", ""),
    )
    client: DifyClient = request.app.state.dify_client
    settings: Settings = request.app.state.settings

    if method == "initialize":
        return rpc_ok(
            req_id,
            {
                "protocolVersion": "2025-06-18",
                "serverInfo": {"name": SERVICE, "version": "0.2.0"},
                "capabilities": {"tools": {}},
                "instructions": f"Dify 接入形态: {client.mode}",
            },
        )
    if method == "tools/list":
        return rpc_ok(req_id, {"tools": await tool_list(settings, client)})
    if method != "tools/call":
        return rpc_err(req_id, -32601, f"不支持的方法: {method}")

    params = body.get("params") or {}
    tool_name = str(params.get("name") or "")
    args = params.get("arguments") or {}

    apps = await load_catalog(settings)
    app = next((a for a in apps if a.get("tool_name") == tool_name), None)

    if app is None and tool_name != TOOL_WORKFLOW_RUN["name"]:
        return rpc_err(req_id, -32601, f"未实现的工具: {tool_name}")

    workflow = (app or {}).get("name") or str(args.get("workflow") or settings.dify.default_workflow or "")
    if not workflow:
        return rpc_err(req_id, -32602, "workflow 不能为空")
    api_key = (app or {}).get("api_key") or ""

    # 入参形状有两种：
    #   目录模式：schema 扁平（{"po": "..."}），参数直接就是 inputs
    #   单应用模式：兼容历史调用方的 {"inputs": {...}}
    if isinstance(args.get("inputs"), dict):
        inputs = args["inputs"]
    else:
        inputs = {k: v for k, v in args.items() if k != "workflow"}

    try:
        payload: dict[str, Any] = await client.run_workflow(workflow, inputs, ctx, api_key=api_key)
    except (UpstreamError, UpstreamUnavailable) as exc:
        # 我们自己的上游错误：消息是受控的、对排障有用（例如 Dify 的 400 原文）
        log.warning("Dify 调用失败：%s", exc)
        payload = {"ok": False, "data": None, "error": f"Dify 调用失败: {exc}"}
    except Exception as exc:
        log.exception("Dify 调用失败（未预期）", extra={"extra_fields": {"workflow": workflow}})
        payload = {"ok": False, "data": None, "error": f"Dify 调用失败: {type(exc).__name__}"}

    payload.setdefault("meta", {})
    payload["meta"].update(
        {"mode": client.mode, "workflow": workflow, "tool": tool_name, "app_id": (app or {}).get("app_id", "")}
    )
    emit_audit(
        AuditEvent(
            kind="tool.call",
            actor=ctx.user_id,
            subject=tool_name,
            outcome="ok" if payload.get("ok") else "error",
            trace_id=ctx.trace_id,
            run_id=ctx.run_id,
            agent=SERVICE,
            detail={
                "mode": client.mode,
                "workflow": workflow,
                "app_id": (app or {}).get("app_id", ""),
            },
        )
    )
    return rpc_ok(req_id, rpc_tool_result(payload))


def create_app(settings: Settings | None = None) -> FastAPI:
    from fastapi import APIRouter

    global router
    settings = settings or get_settings()
    app = create_service_app(service_name=SERVICE, title="Dify MCP Server", settings=settings)
    app.state.dify_client = build_dify_client(settings)

    router = APIRouter()

    @router.post("/mcp")
    async def _mcp(request: Request) -> dict:
        return await mcp(request)

    app.include_router(router)
    return app


app = create_app()
_ = asyncio  # 保留（后台任务扩展用）
