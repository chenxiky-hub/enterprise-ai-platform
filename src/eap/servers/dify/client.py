"""Dify 接入客户端。

两种形态，按配置择一：
  NativeMCPDifyClient    Dify 原生 workflow-as-MCP（POST /mcp/server/<server_code>/mcp）
                         自托管/企业部署需有效企业版 license，否则该端点拒绝请求。
  WorkflowApiDifyClient  Dify App API（POST /v1/workflows/run，Bearer App Key），社区版可用。

硬约束（fail-closed）：Dify 内部的模型 provider 必须指向 llm-gateway。
Dify 侧无法通过 API 自证，故要求显式声明 model_via_gateway，未声明时构造即失败。
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

import httpx

from eap.contracts import RunContext
from eap.errors import ContractViolation, UpstreamError, UpstreamUnavailable
from eap.observability import outbound_headers
from eap.settings import Settings

log = logging.getLogger(__name__)


class DifyClient(Protocol):
    mode: str

    async def run_workflow(
        self, workflow: str, inputs: dict[str, Any], ctx: RunContext, *, api_key: str = ""
    ) -> dict[str, Any]: ...


def _guard_model_gateway(settings: Settings, mode: str) -> None:
    if mode == "unconfigured":
        return
    if not settings.dify.model_via_gateway:
        raise RuntimeError(
            "拒绝启动：Dify 内部模型 provider 未声明指向 llm-gateway。"
            "请把 Dify 模型基址改为网关别名(fast/default/strong)后设置 EAP_DIFY__MODEL_VIA_GATEWAY=true。"
        )


class NativeMCPDifyClient:
    mode = "native_mcp"

    def __init__(self, url: str, timeout_s: float = 100.0) -> None:
        self._url = url
        self._timeout = timeout_s

    async def run_workflow(self, workflow: str, inputs: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
        headers = outbound_headers(ctx.to_headers()) | {"MCP-Protocol-Version": "2025-06-18"}
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as http:
                init = await http.post(
                    self._url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "eap", "version": "0.1.0"},
                        },
                    },
                )
                if init.status_code == 402 or init.status_code == 403:
                    raise ContractViolation(
                        "Dify MCP 端点拒绝访问：自托管需有效企业版 license", details={"status": init.status_code}
                    )
                init.raise_for_status()

                listing = await http.post(
                    self._url, headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
                )
                listing.raise_for_status()
                tools = listing.json().get("result", {}).get("tools", [])
                if not tools:
                    raise UpstreamError("Dify MCP 未暴露任何工具")
                tool_name = tools[0]["name"]

                call = await http.post(
                    self._url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": inputs or {"query": workflow}},
                    },
                )
                call.raise_for_status()
                body = call.json()
        except httpx.TimeoutException as exc:
            raise UpstreamUnavailable("Dify 超时") from exc
        except httpx.TransportError as exc:
            raise UpstreamUnavailable("Dify 不可达") from exc

        if "error" in body:
            raise UpstreamError(f"Dify MCP 错误: {body['error'].get('message')}")
        return {"ok": True, "data": body.get("result"), "error": ""}


class WorkflowApiDifyClient:
    mode = "workflow_api"

    def __init__(self, api_base: str, api_key: str, timeout_s: float = 100.0) -> None:
        self._base = api_base.rstrip("/")
        self._key = api_key
        self._timeout = timeout_s

    async def parameters(self) -> dict[str, Any]:
        """读取该 App 的输入变量定义（GET /parameters）。

        为什么需要它：模型的入参靠工具描述来猜，描述里不写真实变量名，
        它就会编一个（实测编出了 order_id，而工作流要的是 po）。
        """
        headers = {"Authorization": f"Bearer {self._key}"}
        try:
            async with httpx.AsyncClient(timeout=15) as http:
                resp = await http.get(f"{self._base}/parameters", headers=headers)
        except httpx.HTTPError as exc:
            log.warning("读取 Dify 参数失败：%s", type(exc).__name__)
            return {}
        if resp.status_code != 200:
            log.warning("读取 Dify 参数失败：HTTP %s", resp.status_code)
            return {}
        return resp.json()

    async def run_workflow(
        self,
        workflow: str,
        inputs: dict[str, Any],
        ctx: RunContext,
        *,
        api_key: str = "",
    ) -> dict[str, Any]:
        # 目录化之后一个适配器服务多个应用，凭据按应用传；
        # 不传就回落到实例上配置的那把（单应用老部署）。
        headers = outbound_headers(ctx.to_headers()) | {
            "Authorization": f"Bearer {api_key or self._key}",
            "Content-Type": "application/json",
        }
        payload = {"inputs": inputs or {"query": workflow}, "response_mode": "blocking", "user": f"eap:{ctx.user_id}"}
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as http:
                resp = await http.post(f"{self._base}/workflows/run", json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise UpstreamUnavailable("Dify 超时") from exc
        except httpx.TransportError as exc:
            raise UpstreamUnavailable("Dify 不可达") from exc

        if resp.status_code == 401:
            raise UpstreamError("Dify App Key 无效")
        if resp.status_code >= 500:
            raise UpstreamUnavailable(f"Dify 返回 {resp.status_code}")
        if resp.status_code >= 400:
            # 带上 Dify 的原始错误信息：400 多半是入参不匹配，
            # 只说 "返回 400" 让排查变成猜谜。
            raise UpstreamError(f"Dify 返回 {resp.status_code}: {resp.text[:180]}")

        body = resp.json()
        data = body.get("data") or {}
        if data.get("status") != "succeeded":
            return {"ok": False, "data": data, "error": f"Dify 工作流状态 {data.get('status')}: {data.get('error')}"}
        return {
            "ok": True,
            "error": "",
            "data": {
                "outputs": data.get("outputs"),
                "workflow_run_id": body.get("workflow_run_id"),
                "elapsed_time": data.get("elapsed_time"),
                "total_tokens": data.get("total_tokens"),
            },
        }


class UnconfiguredDifyClient:
    """未配置 Dify 接入。

    行为分环境，但**任何环境都不崩**（崩了会让整栈起不来，装平台的企业不一定马上接 Dify）：
      local/test    返回确定性占位，方便前端联调
      staging/prod  不暴露工具（tools/list 返回空），真被调用则明确报"未配置"，
                    绝不返回假数据——那会让人以为工作流真的跑过了
    """

    mode = "unconfigured"

    def __init__(self, environment: str) -> None:
        self._prod = environment in ("staging", "prod")
        if self._prod:
            log.warning("Dify 未配置：适配器以 unconfigured 模式运行，不暴露工具")
        else:
            log.warning("Dify 未配置：使用占位客户端，仅限本地开发")

    async def run_workflow(
        self, workflow: str, inputs: dict[str, Any], ctx: RunContext, *, api_key: str = ""
    ) -> dict[str, Any]:
        if self._prod:
            # 生产绝不返回假输出：宁可明确失败
            return {
                "ok": False,
                "data": None,
                "error": "Dify 未配置（请设置 EAP_DIFY__API_BASE + EAP_DIFY__API_KEY）",
            }
        return {
            "ok": True,
            "error": "",
            "data": {
                "outputs": {"摘要": f"[未配置 Dify] 占位结果：{workflow}", "输入": inputs},
                "workflow_run_id": "unconfigured",
            },
        }


def build_dify_client(settings: Settings) -> DifyClient:
    cfg = settings.dify
    if cfg.mcp_url:
        _guard_model_gateway(settings, "native_mcp")
        return NativeMCPDifyClient(cfg.mcp_url, cfg.timeout_s)
    if cfg.api_base and cfg.api_key.get_secret_value():
        _guard_model_gateway(settings, "workflow_api")
        return WorkflowApiDifyClient(cfg.api_base, cfg.api_key.get_secret_value(), cfg.timeout_s)
    return UnconfiguredDifyClient(settings.environment)
