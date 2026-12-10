"""人工卡点（HITL）：暂停、恢复、不重跑上游。

真机验证过 API 全链路，这里用 MemorySaver 把语义钉死，避免以后调调度时悄悄坏掉：

1. 跑到 approval 节点必须**暂停**（status=waiting），而不是失败、也不是继续往下跑
2. 恢复后必须**从卡点继续**：上游节点不重新执行（用调用计数验证）
3. 恢复值要落进节点输出（谁批的、批注），否则事后无法回答"这一步是谁放行的"
"""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import MemorySaver

from eap.flows.executors import approval_executor
from eap.flows.runner import FlowRunner, RunContext

SPEC = {
    "name": "hitl",
    "nodes": [
        {"id": "q", "type": "input", "config": {"key": "po"}},
        {"id": "g", "type": "approval", "config": {"title": "确认继续", "reason": "涉及外部数据"}},
        {"id": "o", "type": "join", "config": {}},
    ],
    "edges": [{"source": "q", "target": "g"}, {"source": "g", "target": "o"}],
}


@pytest.mark.asyncio
async def test_pause_then_resume_without_rerun() -> None:
    calls = {"input": 0}

    async def input_exec(node, upstream, run_input, ctx):
        calls["input"] += 1
        return {"value": run_input.get("po", "")}

    async def join_exec(node, upstream, run_input, ctx):
        return {"merged": {k: v for k, v in upstream.items()}}

    runner = FlowRunner({"input": input_exec, "join": join_exec, "approval": approval_executor})
    ctx = RunContext(run_id="fr_hitl_test", trace_id="t1", user_id="u1", authorization="")
    cp = MemorySaver()

    first = await runner.run(SPEC, {"po": "PO1"}, ctx, checkpointer=cp)
    assert first.status == "waiting", "卡点必须暂停，而不是继续跑或判失败"
    assert first.pending and first.pending.get("node_id") == "g"
    assert [s.node_id for s in first.steps] == ["q"], "卡点之后的节点不应执行"
    assert calls["input"] == 1

    second = await runner.run(
        SPEC, {}, ctx, checkpointer=cp, resume={"approved": True, "by": "u2", "note": "同意"}
    )
    assert second.status == "succeeded"
    by_id = {s.node_id: s for s in second.steps}
    assert by_id["g"].output["approved"] is True
    assert by_id["g"].output["by"] == "u2"
    assert "o" in by_id, "恢复后必须把卡点之后的节点跑完"
    # 关键：上游没有重跑。恢复是"继续"，不是"回放"
    assert calls["input"] == 1, "恢复时不应重新执行已完成的节点"


@pytest.mark.asyncio
async def test_reject_marks_downstream_failed() -> None:
    async def input_exec(node, upstream, run_input, ctx):
        return {"value": "PO1"}

    async def join_exec(node, upstream, run_input, ctx):
        return {"merged": dict(upstream)}

    runner = FlowRunner({"input": input_exec, "join": join_exec, "approval": approval_executor})
    ctx = RunContext(run_id="fr_hitl_reject", trace_id="t2", user_id="u1", authorization="")
    cp = MemorySaver()

    await runner.run(SPEC, {"po": "PO1"}, ctx, checkpointer=cp)
    res = await runner.run(SPEC, {}, ctx, checkpointer=cp, resume={"approved": False, "note": "不批"})

    by_id = {s.node_id: s for s in res.steps}
    assert by_id["g"].status == "failed"
    assert "审批未通过" in by_id["g"].error
    assert by_id["o"].status in ("skipped", "gated"), "驳回后下游不允许继续执行"
    assert res.status != "succeeded"
