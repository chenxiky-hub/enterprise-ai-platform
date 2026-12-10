from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

RiskLevel = Literal["read", "write"]


class ToolDescriptor(BaseModel):
    """工具能力声明。MCP Gateway 与 MCP Server 都按它说话。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(
        pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$",
        max_length=96,
        description="命名空间.动作，如 ifs.order_status",
    )
    description: str = Field(max_length=512)
    input_schema: dict[str, Any]
    risk: RiskLevel = "read"
    upstream: str = Field(default="", max_length=64)
    tags: tuple[str, ...] = ()

    def to_mcp(self) -> dict[str, Any]:
        """按 MCP 规范输出工具声明。

        风险等级用**标准字段** ``annotations`` 表达（readOnlyHint / destructiveHint），
        不用自定义键——否则别人接第三方 MCP Server 时读不懂。
        网关侧对**缺失 annotations 的工具一律按 write 处理**（fail-closed）。
        """
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "title": self.description[:64],
                "readOnlyHint": self.risk == "read",
                "destructiveHint": self.risk == "write",
                "openWorldHint": False,
            },
        }


class MCPToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


def rpc_ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def rpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def rpc_tool_result(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}],
        "isError": not bool(payload.get("ok", False)),
    }
