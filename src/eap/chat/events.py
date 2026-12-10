"""对话流事件契约（v1）。

这是前后端之间唯一的实时契约。前端只允许消费这里定义的 event 名与字段，
禁止自己猜字段——契约变更必须升 EVENT_VERSION 并在 CHANGELOG 记录。

事件顺序（正常一轮）：
  message_start → (reasoning_delta*) → (text_delta*) → (tool_call → tool_result)* → done
异常：
  message_start → error

event 名直接作为 SSE 的 `event:` 行，`data:` 为该事件的 JSON。
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

EVENT_VERSION = "1.3.0"


class EventType(StrEnum):
    MESSAGE_START = "message_start"
    REASONING_DELTA = "reasoning_delta"
    TEXT_DELTA = "text_delta"
    # 降级通知（v1.3.0 新增）：主模型不可用已切到备用/静态兜底。
    # 前端未知事件会被 switch 静默跳过，因此老前端收到此事件不会崩。
    DEGRADED = "degraded"
    # 多 Agent 编排事件（v1.1.0 新增；单 Agent 对话不会出现）
    RUN_START = "run_start"
    STEP_START = "step_start"
    STEP_END = "step_end"
    RUN_END = "run_end"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    SEARCH_RESULT = "search_result"
    DONE = "done"
    ERROR = "error"


# 每类事件的载荷字段约定。
# required：必须出现；optional：允许出现但可缺省。
# 之所以还要这份表：payload 是 dict，pydantic 管不到字段名，
# 而"同一个事件两条链路发不同字段名"已经造成过一次前端崩溃（args vs arguments）。
PAYLOAD_SPEC: dict[str, dict[str, tuple[str, ...]]] = {
    "message_start": {"required": (), "optional": ("provider", "vendor", "model_name")},
    "reasoning_delta": {"required": ("text",), "optional": ("index",)},
    "text_delta": {"required": ("text",), "optional": ()},
    "tool_call": {"required": ("tool", "args"), "optional": ("agent", "round", "arguments")},
    "tool_result": {
        "required": ("tool", "ok"),
        "optional": ("data", "elapsed_ms", "agent", "error", "cached"),
    },
    "search_result": {"required": (), "optional": ("hits", "count", "query")},
    "run_start": {"required": (), "optional": ("task", "agents", "model")},
    "step_start": {"required": ("kind", "agent", "title"), "optional": ("display_name",)},
    "step_end": {
        "required": ("kind", "agent", "title", "status"),
        "optional": ("summary", "tokens", "latency_ms", "display_name", "stop_reason", "cached_hits"),
    },
    "run_end": {"required": (), "optional": ("status", "elapsed_ms", "sufficient", "steps")},
    "done": {"required": (), "optional": ("message", "usage", "prompt_tokens", "completion_tokens")},
    "degraded": {
        "required": ("message",),
        "optional": ("from_vendor", "from_model", "to_vendor", "to_model", "static"),
    },
    "error": {"required": ("message",), "optional": ("code",)},
}

# 历史别名 → 规范名。写入前自动补齐，避免老链路继续发旧字段把前端搞崩。
_ALIASES: dict[str, dict[str, str]] = {
    "tool_call": {"arguments": "args"},
}


def normalize_payload(event_type: str, data: dict[str, Any]) -> dict[str, Any]:
    """按契约整理载荷：补别名、缺必填则报错。

    自愈（补别名）比抛错更实用：老客户端/老链路继续可用，新代码拿到规范字段。
    但**必填缺失必须抛错** —— 那说明发事件的代码写错了，不能被静默放过。
    """
    spec = PAYLOAD_SPEC.get(event_type)
    if spec is None:
        return data
    out = dict(data)
    for alias, canonical in _ALIASES.get(event_type, {}).items():
        if canonical not in out and alias in out:
            out[canonical] = out[alias]
    missing = [k for k in spec["required"] if out.get(k) in (None, "")]
    if missing:
        raise ValueError(f"事件 {event_type} 缺少必填字段：{', '.join(missing)}")
    return out


class ChatEvent(BaseModel):
    """SSE 帧。to_sse() 产出 `event:` + `data:` 两行。"""

    model_config = ConfigDict(extra="forbid")

    type: EventType
    seq: int = Field(ge=1, description="同一轮内单调递增，前端据此丢弃乱序帧")
    session_id: str
    run_id: str
    trace_id: str = ""
    data: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_contract(self) -> ChatEvent:
        # 出口统一校验：两条链路（对话 / 任务）都从这里过，字段名不可能再分裂
        object.__setattr__(self, "data", normalize_payload(self.type.value, self.data))
        return self

    def to_sse(self) -> str:
        payload = {
            "v": EVENT_VERSION,
            "type": self.type.value,
            "seq": self.seq,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            **self.data,
        }
        # 只保留一个空格，前端按 `data:` 前缀解析
        return f"event: {self.type.value}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


class DoneUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0


ToolStatus = Literal["running", "ok", "error"]
