from __future__ import annotations

import pytest
from pydantic import ValidationError

from eap.contracts import AuditEvent, RunContext, ToolDescriptor, rpc_tool_result


def test_run_context_roundtrip_through_headers():
    ctx = RunContext(user_id="u1", session_id="s1", data_scope="warehouse=NB", agent="ifsserver")
    rebuilt = RunContext.from_headers(ctx.to_headers())
    assert rebuilt.user_id == "u1"
    assert rebuilt.session_id == "s1"
    assert rebuilt.data_scope == "warehouse=NB"
    assert rebuilt.run_id == ctx.run_id


def test_run_context_is_immutable():
    ctx = RunContext(user_id="u1")
    with pytest.raises(ValidationError):
        ctx.user_id = "u2"  # type: ignore[misc]


def test_run_context_rejects_empty_user():
    with pytest.raises(ValidationError):
        RunContext(user_id="")


def test_tool_name_must_be_namespaced():
    with pytest.raises(ValidationError):
        ToolDescriptor(name="order_status", description="x", input_schema={})
    ok = ToolDescriptor(name="ifs.order_status", description="x", input_schema={})
    assert ok.risk == "read"


def test_rpc_tool_result_marks_error():
    ok = rpc_tool_result({"ok": True, "data": {"a": 1}})
    bad = rpc_tool_result({"ok": False, "error": "boom"})
    assert ok["isError"] is False
    assert bad["isError"] is True


def test_audit_event_validates_outcome():
    AuditEvent(kind="tool.call", actor="u", subject="ifs.order_status", outcome="ok")
    with pytest.raises(ValidationError):
        AuditEvent(kind="tool.call", actor="u", subject="x", outcome="weird")
