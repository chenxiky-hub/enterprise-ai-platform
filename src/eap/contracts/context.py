from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

HEADER_MAP = {
    "run_id": "x-eap-run-id",
    "user_id": "x-eap-user-id",
    "session_id": "x-eap-session-id",
    "data_scope": "x-eap-data-scope",
    "agent": "x-eap-agent",
}


def new_run_id() -> str:
    return uuid.uuid4().hex


class RunContext(BaseModel):
    """一次请求的身份与追踪上下文，跨服务透传。

    data_scope 是"数据权限"的紧凑表示（如 warehouse=NB;org=SC），
    由统一身份中心签发，MCP Server 侧据此做行级过滤。
    注意：本对象只承载"已认证的身份"，不含任何凭据。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    user_id: str = Field(min_length=1, max_length=64)
    session_id: str = Field(default="default", max_length=64)
    run_id: str = Field(default_factory=new_run_id, max_length=64)
    trace_id: str = Field(default="", max_length=32)
    data_scope: str = Field(default="", max_length=256)
    agent: str = Field(default="orchestrator", max_length=64)
    roles: tuple[str, ...] = ()

    def to_headers(self) -> dict[str, str]:
        h = {
            HEADER_MAP["run_id"]: self.run_id,
            HEADER_MAP["user_id"]: self.user_id,
            HEADER_MAP["session_id"]: self.session_id,
            HEADER_MAP["agent"]: self.agent,
        }
        if self.data_scope:
            h[HEADER_MAP["data_scope"]] = self.data_scope
        return h

    @classmethod
    def from_headers(cls, headers: dict[str, str], *, trace_id: str = "", fallback_user: str = "") -> RunContext:
        lower = {str(k).lower(): v for k, v in headers.items()}
        return cls(
            user_id=lower.get(HEADER_MAP["user_id"]) or fallback_user or "anonymous",
            session_id=lower.get(HEADER_MAP["session_id"], "default"),
            run_id=lower.get(HEADER_MAP["run_id"]) or new_run_id(),
            trace_id=trace_id,
            data_scope=lower.get(HEADER_MAP["data_scope"], ""),
            agent=lower.get(HEADER_MAP["agent"], "orchestrator"),
        )

    def as_span_attributes(self) -> dict[str, Any]:
        return {
            "eap.user_id": self.user_id,
            "eap.run_id": self.run_id,
            "eap.session_id": self.session_id,
            "eap.agent": self.agent,
        }
