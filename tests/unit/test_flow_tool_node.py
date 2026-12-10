"""工具节点：网关返回 ok:false 时必须判定节点失败。

真机上发生过：MCP 网关对参数校验失败返回 200 + {"ok": false, "error": {...}}，
执行器把它当成功透传，于是三个工具节点全绿、Agent 拿到空数据还给出了"不一致"的结论。
这类"看起来跑通了"的假成功，比直接报错危险得多——所以钉成测试。
"""

from __future__ import annotations

import pytest

from eap.flows.executors import _resolve_ref, _subst, build_executors
from eap.flows.runner import RunContext


class _FakeSettings:
    class chat:  # noqa: N801
        tool_gateway_url = "http://127.0.0.1:9002"
        tool_timeout_s = 5.0


def _ctx() -> RunContext:
    return RunContext(run_id="fr_x", trace_id="t", user_id="u", authorization="Bearer x")


def test_subst_handles_nested_arrays() -> None:
    """数组参数里的引用不替换 → 工具收到字面量 "$q.value" 并返回空结果。"""
    args = {"order_nos": ["$q.value"], "limit": 5, "nested": {"po": "$q.value"}}
    out = _subst(args, {}, {"po": "PO123"})
    # 注意：$q.value 里的 q 是上游节点名，这里没有上游 → 空串
    assert out["order_nos"] == [""]
    assert out["limit"] == 5
    assert out["nested"]["po"] == ""


def test_resolve_ref_supports_list_index() -> None:
    upstream = {"pick": {"result": {"data": [{"order_qty": 1740}]}}}
    assert _resolve_ref("$pick.result.data.0.order_qty", upstream, {}) == 1740
    assert _resolve_ref("$pick.result.data.9.order_qty", upstream, {}) == ""


async def test_tool_ok_false_marks_node_failed(monkeypatch) -> None:
    """网关 ok:false（参数校验失败）不能被当成成功。"""

    async def fake_invoke(self, name, arguments, authorization, **kwargs):
        return {"ok": False, "error": {"code": "CONTRACT_VIOLATION", "message": "参数不合法"}}

    monkeypatch.setattr("eap.chat.toolbox.ToolBox.invoke", fake_invoke)

    executors = build_executors(_FakeSettings(), sm=None)  # type: ignore[arg-type]
    node = {"id": "st", "type": "tool", "config": {"tool": "ifs.order_status", "args": {"order_nos": ["PO1"]}}}
    with pytest.raises(RuntimeError, match="CONTRACT_VIOLATION"):
        await executors["tool"](node, {}, {}, _ctx())


async def test_tool_ok_true_passes_through(monkeypatch) -> None:
    async def fake_invoke(self, name, arguments, authorization, **kwargs):
        return {"ok": True, "result": {"data": [{"status": "待接收"}]}}

    monkeypatch.setattr("eap.chat.toolbox.ToolBox.invoke", fake_invoke)

    executors = build_executors(_FakeSettings(), sm=None)  # type: ignore[arg-type]
    node = {"id": "st", "type": "tool", "config": {"tool": "ifs.order_status", "args": {}}}
    out = await executors["tool"](node, {}, {}, _ctx())
    # 输出已扁平化：图里写 $st.data.0.status，而不是 $st.result.result.data.0.status
    assert out["data"][0]["status"] == "待接收"
    assert out["ok"] is True
    assert out["tool"] == "ifs.order_status"
