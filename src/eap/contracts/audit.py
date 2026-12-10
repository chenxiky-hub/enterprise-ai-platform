from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

AuditKind = str


class AuditEvent(BaseModel):
    """审计事件：设计图"用户审计"的唯一输入形态。

    维度刻意覆盖：用户(actor) / Agent / 模型(subject) / MCP / 知识库 / 工具(subject)。
    落库表 audit_logs，禁止更新与删除（append-only）。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: AuditKind = Field(
        max_length=48, description="tool.call / tool.denied / model.call / rag.retrieve / auth.fail"
    )
    actor: str = Field(max_length=64)
    subject: str = Field(max_length=128)
    outcome: str = Field(pattern=r"^(ok|denied|error)$")
    trace_id: str = Field(default="", max_length=32)
    run_id: str = Field(default="", max_length=64)
    agent: str = Field(default="", max_length=64)
    detail: dict[str, Any] = Field(default_factory=dict)
    ts: float = Field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump()
