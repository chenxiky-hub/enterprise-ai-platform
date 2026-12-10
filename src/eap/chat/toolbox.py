"""工具箱：把 MCP 网关的工具能力接到模型上。

两个必须处理的转换：

1. **工具名**：MCP 用 `ifs.order_status`（带点），但 OpenAI 兼容接口要求
   `^[a-zA-Z0-9_-]{1,64}$`——**点是非法的**，厂商会直接 400。
   所以对外用 `ifs__order_status`，调用时再映射回真名。映射表按请求构建，不靠字符串解析。

2. **schema 位置**：MCP 是 `inputSchema` 平铺，OpenAI 要 `function.parameters` 嵌套。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from eap.errors import UpstreamError, UpstreamUnavailable
from eap.observability.tracing import outbound_headers

log = logging.getLogger(__name__)

_SEP = "__"


def to_openai_name(mcp_name: str) -> str:
    """MCP 工具名 → OpenAI 函数名（点换成双下划线，保证合法且可逆）。"""
    return mcp_name.replace(".", _SEP)


# 工具用途提示：模型选错工具的直接原因是描述太笼统。
# 这三条来自实物反馈：问"采购单到哪了"时，模型同时调了 Dify 工作流和知识库检索，
# 而真正能回答的是 ifs.*（Dify 只是文本摘要，不含实时单据数据）。
_USAGE_HINTS = {
    "ifs.": "（查真实单据用本工具；参数必须是规范单号，如 PO202609210019，不要传整句）",
    "dify.": "（仅生成文字摘要，不含实时单据数据；要回答单据状态请用 ifs.* 工具）",
    "kb.": "（查公司制度/流程/文档；不查单据状态）",
}


def _with_usage_hint(item: dict[str, Any]) -> dict[str, Any]:
    name = str(item.get("name") or "")
    for prefix, hint in _USAGE_HINTS.items():
        if name.startswith(prefix):
            desc = str(item.get("description") or "")
            if hint not in desc:
                item = {**item, "description": (desc + hint)[:1000]}
            break
    return item


class ToolBox:
    """MCP 网关的客户端。所有工具调用都必须经过它（= 经过网关的闸门）。"""

    def __init__(self, base_url: str, *, timeout_s: float = 30.0) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s

    async def specs(self, authorization: str) -> list[dict[str, Any]]:
        """拉取当前身份可见的 MCP 工具（网关已按权限过滤）。"""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as http:
                resp = await http.get(f"{self._base}/v1/tools", headers={"Authorization": authorization})
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("MCP 网关不可达") from exc
        if resp.status_code >= 400:
            raise UpstreamError(f"MCP 网关返回 {resp.status_code}")
        items = list(resp.json().get("items") or [])
        return [_with_usage_hint(it) for it in items]

    async def invoke(
        self,
        mcp_name: str,
        arguments: dict[str, Any],
        authorization: str,
        *,
        session_id: str = "",
        run_id: str = "",
    ) -> dict[str, Any]:
        """执行一次工具调用。返回网关的完整响应体（含 ok/result/elapsed_ms）。"""
        body = {"arguments": arguments, "session_id": session_id, "run_id": run_id}
        # 注入 traceparent：否则工具调用会在 MCP 网关里生成新 trace，
        # 主链路里就看不到"这一轮对话调了哪个工具"。
        headers = outbound_headers({"Authorization": authorization, "Content-Type": "application/json"})
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as http:
                resp = await http.post(f"{self._base}/v1/tools/{mcp_name}", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("MCP 网关不可达") from exc

        if resp.status_code >= 500:
            raise UpstreamUnavailable(f"MCP 网关返回 {resp.status_code}")
        if resp.status_code >= 400:
            # 403/422/409 都是"工具没执行"，把网关的错误原样带回给模型，让它自己修正
            try:
                payload = resp.json()
            except ValueError:
                payload = {}
            err = payload.get("error") or {}
            return {
                "ok": False,
                "error": {
                    "code": err.get("code") or f"HTTP_{resp.status_code}",
                    "message": err.get("message") or resp.text[:200],
                },
                "elapsed_ms": 0,
            }
        return dict(resp.json())


def build_openai_tools(specs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """MCP 工具声明 → OpenAI tools 数组 + (openai名 → mcp名) 映射。"""
    tools: list[dict[str, Any]] = []
    name_map: dict[str, str] = {}
    for spec in specs:
        mcp_name = str(spec.get("name") or "")
        if not mcp_name:
            continue
        alias = to_openai_name(mcp_name)
        name_map[alias] = mcp_name
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": alias,
                    "description": str(spec.get("description") or "")[:1024],
                    "parameters": spec.get("input_schema") or {"type": "object", "properties": {}},
                },
            }
        )
    return tools, name_map
