"""编排图规格与执行器。

钉住五条不变量（每条都对应一次真实翻车方式）：

1. **有环必须被拒绝** —— 运行时才发现就是死锁/超时
2. **孤立节点必须被拒绝** —— 多半是漏连了一条线，跑起来会"结果少一半"
3. **层内并行** —— 串行跑 3 个 300ms 节点要 900ms，并行应在 350ms 内
4. **失败向下传播为 skipped** —— 不能拿空输入硬跑（那是幻觉的温床）
5. **条件分支真的分流** —— true/false 边各走各的
"""

from __future__ import annotations

import asyncio
import time

import pytest

from eap.flows.runner import FlowRunner, RunContext
from eap.flows.spec import parse_spec, summarize


def _ctx() -> RunContext:
    return RunContext(run_id="fr_test", trace_id="t", user_id="u")


def test_layers_and_summary() -> None:
    spec = parse_spec(
        {
            "nodes": [
                {"id": "a", "type": "input"},
                {"id": "b", "type": "input"},
                {"id": "j", "type": "join"},
            ],
            "edges": [
                {"source": "a", "target": "j"},
                {"source": "b", "target": "j"},
            ],
        }
    )
    from eap.flows.spec import layers

    ls = layers(spec.model_dump())
    assert ls == [["a", "b"], ["j"]]
    s = summarize(spec.model_dump())
    assert s["nodes"] == 3 and s["layers"] == 2 and s["max_parallel"] == 2


def test_cycle_rejected() -> None:
    with pytest.raises(ValueError, match="环"):
        parse_spec(
            {
                "nodes": [{"id": "a", "type": "input"}, {"id": "b", "type": "join"}],
                "edges": [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
            }
        )


def test_unknown_endpoint_rejected() -> None:
    with pytest.raises(ValueError, match="不存在"):
        parse_spec(
            {
                "nodes": [{"id": "a", "type": "input"}],
                "edges": [{"source": "a", "target": "ghost"}],
            }
        )


def test_isolated_node_rejected() -> None:
    with pytest.raises(ValueError, match="孤立节点"):
        parse_spec(
            {
                "nodes": [
                    {"id": "a", "type": "input"},
                    {"id": "b", "type": "join"},
                    {"id": "c", "type": "join"},
                ],
                "edges": [{"source": "a", "target": "b"}],
            }
        )


def test_duplicate_id_rejected() -> None:
    with pytest.raises(ValueError, match="重复"):
        parse_spec(
            {
                "nodes": [{"id": "a", "type": "input"}, {"id": "a", "type": "join"}],
                "edges": [{"source": "a", "target": "a"}],
            }
        )


async def test_same_layer_runs_in_parallel() -> None:
    async def slow(node, upstream, run_input, ctx):
        await asyncio.sleep(0.3)
        return {"text": node["id"]}

    spec = {
        "nodes": [
            {"id": "a", "type": "agent"},
            {"id": "b", "type": "agent"},
            {"id": "c", "type": "agent"},
            {"id": "j", "type": "join"},
        ],
        "edges": [
            {"source": "a", "target": "j"},
            {"source": "b", "target": "j"},
            {"source": "c", "target": "j"},
        ],
        "limits": {"max_nodes": 8, "max_concurrency": 3, "max_seconds": 5},
    }
    runner = FlowRunner({"agent": slow, "join": _join})
    t0 = time.monotonic()
    res = await runner.run(spec, {}, _ctx())
    elapsed = time.monotonic() - t0
    assert res.status == "succeeded"
    assert elapsed < 0.6, f"层内没并行：{elapsed:.2f}s（串行应约 0.9s）"
    assert res.output["text"].count("\n\n") == 2


async def _join(node, upstream, run_input, ctx):
    text = "\n\n".join(str((v or {}).get("text", "")) for _, v in upstream.items())
    return {"text": text}


async def test_failure_propagates_as_skipped() -> None:
    async def boom(node, upstream, run_input, ctx):
        raise RuntimeError("上游炸了")

    async def ok(node, upstream, run_input, ctx):
        return {"text": "不该跑到这里"}

    spec = {
        "nodes": [
            {"id": "a", "type": "agent"},
            {"id": "b", "type": "agent"},
            {"id": "c", "type": "join"},
        ],
        "edges": [
            {"source": "a", "target": "b"},
            {"source": "b", "target": "c"},
        ],
    }
    runner = FlowRunner({"agent": ok, "join": ok})

    # 只为 a 注入失败
    async def a_fail(node, upstream, run_input, ctx):
        if node["id"] == "a":
            raise RuntimeError("上游炸了")
        return {"text": "ok"}

    runner = FlowRunner({"agent": a_fail, "join": ok})
    res = await runner.run(spec, {}, _ctx())
    by_id = {s.node_id: s for s in res.steps}
    assert by_id["a"].status == "failed"
    assert by_id["b"].status == "skipped", "上游失败时下游不能拿空输入硬跑"
    assert by_id["c"].status == "skipped"
    assert res.status == "failed"


async def test_condition_branch_splits() -> None:
    async def cond(node, upstream, run_input, ctx):
        return {"branch": "true" if node["id"] == "c" else "false"}

    async def txt(node, upstream, run_input, ctx):
        return {"text": node["id"]}

    spec = {
        "nodes": [
            {"id": "c", "type": "condition"},
            {"id": "yes", "type": "agent"},
            {"id": "no", "type": "agent"},
            {"id": "j", "type": "join"},
        ],
        "edges": [
            {"source": "c", "target": "yes", "when": "true"},
            {"source": "c", "target": "no", "when": "false"},
        ],
    }
    runner = FlowRunner({"condition": cond, "agent": txt, "join": _join})
    res = await runner.run(spec, {}, _ctx())
    by_id = {s.node_id: s for s in res.steps}
    assert by_id["yes"].status == "ok"
    # 条件不满足是"按设计跳过"（gated），不是"上游失败"（skipped）——
    # 两者混用会让 verdict 汇总把正常流程判成"无法判定"
    assert by_id["no"].status == "gated"


async def test_budget_timeout_marks_failed() -> None:
    async def sleep_long(node, upstream, run_input, ctx):
        await asyncio.sleep(2)
        return {"text": "late"}

    spec = {
        "nodes": [{"id": "a", "type": "agent"}, {"id": "b", "type": "join"}],
        "edges": [{"source": "a", "target": "b"}],
        "limits": {"max_nodes": 4, "max_concurrency": 2, "max_seconds": 1},
    }
    runner = FlowRunner({"agent": sleep_long, "join": _join})
    t0 = time.monotonic()
    res = await runner.run(spec, {}, _ctx())
    assert time.monotonic() - t0 < 1.8, "超时预算没生效"
    assert res.steps[0].status == "failed"
    assert "超时" in res.steps[0].error or "预算" in res.steps[0].error
