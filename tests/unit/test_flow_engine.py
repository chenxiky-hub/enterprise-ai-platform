"""确认编排真的跑在 LangGraph 上（而不是悄悄退回自研循环）。

为什么需要这条：
    换了引擎如果没人钉住，某天有人为了"修个 bug"把 run 改回自己写循环，
    代码照样能跑、测试照样绿，但 checkpoint / 断点续跑这些能力已经没了。
"""

from __future__ import annotations

import asyncio

from langgraph.checkpoint.memory import MemorySaver

from eap.flows import graph_runner
from eap.flows.runner import FlowRunner, RunContext
from eap.flows.spec import parse_spec


def test_compiled_graph_is_langgraph() -> None:
    from langgraph.graph import StateGraph

    assert StateGraph.__module__.startswith("langgraph.graph")
    assert graph_runner.StateGraph is StateGraph


async def test_runner_uses_langgraph_state_graph() -> None:
    """跑一次最小图，确认状态里有 LangGraph 的 checkpoint 记录。"""

    async def echo(node, upstream, run_input, ctx):
        return {"value": run_input.get("q", "")}

    async def join(node, upstream, run_input, ctx):
        return {"text": next(iter(upstream.values())).get("value", "")}

    spec = {
        "nodes": [{"id": "a", "type": "tool"}, {"id": "b", "type": "join"}],
        "edges": [{"source": "a", "target": "b"}],
        "limits": {"max_nodes": 4, "max_concurrency": 2, "max_seconds": 10},
    }
    ctx = RunContext(run_id="fr_engine_check", trace_id="t", user_id="u")
    parsed = parse_spec(spec, strict=False)
    saver = MemorySaver()
    res = await graph_runner.run_with_langgraph(
        parsed, {"tool": echo, "join": join}, {"q": "hi"}, ctx, checkpointer=saver
    )
    assert res.status == "succeeded"
    assert res.output["text"] == "hi"

    snapshot = saver.get_tuple({"configurable": {"thread_id": ctx.run_id}})
    assert snapshot is not None, "没有 checkpoint：说明没走 LangGraph"
    assert snapshot.checkpoint["channel_values"].get("status", {}).get("b") == "ok"


async def test_legacy_runner_entry_still_works() -> None:
    """FlowRunner.run 是公共出口，换引擎后调用方不该变。"""

    async def echo(node, upstream, run_input, ctx):
        return {"value": 1}

    spec = {"nodes": [{"id": "a", "type": "tool"}], "edges": [], "limits": {"max_seconds": 5}}
    ctx = RunContext(run_id="fr_legacy", trace_id="t", user_id="u")
    res = await FlowRunner({"tool": echo}).run(spec, {}, ctx)
    assert res.counts()["ok_count"] == 1


def test_sync_wrapper() -> None:
    assert asyncio.run(_check()) is True


async def _check() -> bool:
    async def echo(node, upstream, run_input, ctx):
        return {"value": 1}

    spec = {"nodes": [{"id": "a", "type": "tool"}], "edges": [], "limits": {"max_seconds": 5}}
    res = await FlowRunner({"tool": echo}).run(spec, {}, RunContext(run_id="fr_sync", trace_id="t", user_id="u"))
    return res.status == "succeeded"


async def test_seed_reuses_previous_outputs() -> None:
    """重跑复用：seed 里的节点不再执行（省时间省钱），step 标注"复用"。"""
    calls: list[str] = []

    async def tool_fn(node, upstream, run_input, ctx):
        calls.append(node["id"])
        return {"value": 1}

    async def join_fn(node, upstream, run_input, ctx):
        return {"text": "joined"}

    spec = {
        "nodes": [{"id": "a", "type": "tool"}, {"id": "b", "type": "join"}],
        "edges": [{"source": "a", "target": "b"}],
        "limits": {"max_seconds": 10},
    }
    parsed = parse_spec(spec, strict=False)
    ctx = RunContext(run_id="fr_seed", trace_id="t", user_id="u")
    res = await graph_runner.run_with_langgraph(
        parsed, {"tool": tool_fn, "join": join_fn}, {}, ctx, seed={"a": {"value": 42}}
    )
    assert "a" not in calls, "seed 里的节点不该再被执行"
    by_id = {s.node_id: s for s in res.steps}
    assert by_id["a"].output["value"] == 42
    assert by_id["a"].error == "复用上次运行结果"


async def test_only_runs_single_node() -> None:
    """单节点试跑：只执行指定节点，其它节点有 seed 就复用、没有就跳过。"""
    calls: list[str] = []

    async def tool_fn(node, upstream, run_input, ctx):
        calls.append(node["id"])
        return {"value": 9}

    async def join_fn(node, upstream, run_input, ctx):
        calls.append(node["id"])
        return {"text": "x"}

    spec = {
        "nodes": [{"id": "a", "type": "tool"}, {"id": "b", "type": "join"}],
        "edges": [{"source": "a", "target": "b"}],
        "limits": {"max_seconds": 10},
    }
    parsed = parse_spec(spec, strict=False)
    ctx = RunContext(run_id="fr_only", trace_id="t", user_id="u")
    res = await graph_runner.run_with_langgraph(
        parsed, {"tool": tool_fn, "join": join_fn}, {}, ctx, seed={"a": {"value": 5}}, only={"b"}
    )
    assert calls == ["b"], f"只应执行 b，实际执行了 {calls}"
    by_id = {s.node_id: s for s in res.steps}
    assert by_id["a"].error == "复用上次运行结果"
    assert by_id["b"].status == "ok"
