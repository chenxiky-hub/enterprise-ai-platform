"""事件契约：字段名与必填项必须在出口被校验。

真机事故（v0.79.2）：任务模式发 `arguments`、对话发 `args`，
前端读 `args` 得到 undefined → Object.keys(undefined) 崩掉整条消息。
根因不是"某个字段写错"，而是**出口没有契约校验**，同一个事件允许两种形状。

这组测试钉住三件事：
1. 规范字段缺失必须报错（写错了代码不能静默溜过）
2. 历史别名自动补齐（老链路继续可用）
3. 每个事件类型的必填项都有测试覆盖，新增事件类型不写测试会漏
"""

from __future__ import annotations

import pytest

from eap.chat.events import PAYLOAD_SPEC, ChatEvent, EventType, normalize_payload


def _ev(etype: EventType, **data) -> ChatEvent:
    return ChatEvent(type=etype, seq=1, session_id="s1", run_id="r1", trace_id="t1", data=data)


def test_tool_call_alias_is_normalized() -> None:
    """历史字段名 arguments 必须被自动补成 args（而不是让前端拿到 undefined）。"""
    ev = _ev(EventType.TOOL_CALL, tool="ifs.order_status", arguments={"order_nos": ["PO1"]})
    assert ev.data["args"] == {"order_nos": ["PO1"]}
    assert ev.data["arguments"] == {"order_nos": ["PO1"]}  # 保留兼容


def test_tool_call_missing_args_raises() -> None:
    with pytest.raises(ValueError, match="tool_call"):
        _ev(EventType.TOOL_CALL, tool="x")


def test_text_delta_requires_text() -> None:
    with pytest.raises(ValueError, match="text_delta"):
        _ev(EventType.TEXT_DELTA, wrong="x")


def test_step_end_requires_status() -> None:
    with pytest.raises(ValueError, match="status"):
        _ev(EventType.STEP_END, kind="delegate", agent="a", title="t")


def test_error_requires_message() -> None:
    with pytest.raises(ValueError, match="error"):
        _ev(EventType.ERROR)


@pytest.mark.parametrize("etype", list(EventType))
def test_every_event_type_declares_spec(etype: EventType) -> None:
    """新增事件类型必须在 PAYLOAD_SPEC 里声明，否则等于没契约。"""
    assert etype.value in PAYLOAD_SPEC, f"事件 {etype.value} 未在 PAYLOAD_SPEC 声明"


def test_minimal_payloads_for_all_required_fields() -> None:
    """给每个事件造一份最小合法载荷，确保 required 表本身是可满足的。"""
    samples = {
        "message_start": {},
        "reasoning_delta": {"text": "x"},
        "text_delta": {"text": "x"},
        "degraded": {"message": "已降级到 glm-4-plus"},
        "tool_call": {"tool": "t", "args": {}},
        "tool_result": {"tool": "t", "ok": True},
        "search_result": {},
        "run_start": {},
        "step_start": {"kind": "plan", "agent": "planner", "title": "拆解"},
        "step_end": {"kind": "plan", "agent": "planner", "title": "拆解", "status": "ok"},
        "run_end": {},
        "done": {},
        "error": {"message": "boom"},
    }
    for etype in EventType:
        payload = normalize_payload(etype.value, samples[etype.value])
        assert isinstance(payload, dict)
