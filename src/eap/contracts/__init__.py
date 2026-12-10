"""跨服务契约（单一来源，带版本号）。"""

from eap.contracts.audit import AuditEvent
from eap.contracts.context import RunContext
from eap.contracts.mcp import ToolDescriptor, rpc_err, rpc_ok, rpc_tool_result
from eap.contracts.version import CONTRACT_VERSION

__all__ = [
    "CONTRACT_VERSION",
    "AuditEvent",
    "RunContext",
    "ToolDescriptor",
    "rpc_err",
    "rpc_ok",
    "rpc_tool_result",
]
