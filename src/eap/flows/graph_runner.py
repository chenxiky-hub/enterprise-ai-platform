"""编排执行引擎：LangGraph（替换原来的自研分层循环）。

为什么换：
    自研执行器能跑，但缺三样东西——断点续跑（checkpoint）、人工卡点（interrupt）、
    子图/循环这类编排能力，都要自己从零写。LangGraph 是这一层的成熟实现，
    自己维护一套并行调度 + 状态机不划算。

映射关系（保持语义不变，只换执行引擎）：
    spec.nodes  → StateGraph 的节点，函数体仍是原来的 executors（工具/Agent/判定/汇总）
    spec.edges  → add_edge 静态边；**边的条件（success/failure/true/false/always）在节点入口判定**，
                  即"被路由器选中"≠"允许执行"。这样门控逻辑只有一处，避免两套语义打架
    平行执行    → 同一 superstep 内可并发的节点由 LangGraph 调度，并发度用 Semaphore 限流

刻意保留的自研语义：
    · 失败向下传播为 skipped，不拿空输入硬跑
    · gated（边条件不满足）与 skipped（上游失败）分开，前者不影响汇总结论
    · 每节点落 step（输入/输出/耗时/失败原因），LangGraph 只管调度不管我们的审计表
"""

from __future__ import annotations

import asyncio
import operator
import time
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from .runner import FlowResult, NodeExecutor, NodeResult, RunContext, _default_output, _edge_allows
from .spec import FlowSpec, layers

try:  # LangGraph 的状态合并器：并行节点同时写同一个 dict 时不能互相覆盖
    from typing import TypedDict as _TypedDict  # noqa: F401
except ImportError:  # pragma: no cover
    pass


def _merge(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    """并行分支各自写 outputs/status 时做合并，而不是让 LangGraph 报冲突。"""
    return {**(left or {}), **(right or {})}


class FlowState(TypedDict, total=False):
    """编排运行状态。

    outputs / status / errors 用"合并"reducer：同一层里三个工具并行跑，
    每个都往 outputs 里写自己的键，直接覆盖会丢掉兄弟节点的结果。
    steps 用列表拼接：每个节点一条记录，顺序不影响审计。
    """

    input: dict[str, Any]
    outputs: Annotated[dict[str, dict[str, Any]], _merge]
    status: Annotated[dict[str, str], _merge]
    errors: Annotated[dict[str, str], _merge]
    steps: Annotated[list[dict[str, Any]], operator.add]


def _gate(node_id: str, deps: list[dict[str, Any]], state: FlowState) -> tuple[bool, str]:
    """节点入口门控：返回 (能否执行, 不能执行时的状态)。

    这是整套语义的核心——LangGraph 只负责"上游都跑完了就把我唤醒"，
    真正决定"该不该跑"的是这里：上游失败就 skipped，条件不满足就 gated。
    """
    status = state.get("status") or {}
    allowed = True
    blocked = False
    for edge in deps:
        src = status.get(edge["source"], "missing")
        if src == "missing":
            blocked = True
            allowed = False
            continue
        src_result = NodeResult(
            node_id=edge["source"],
            node_type="",
            layer=0,
            status=src,
            output=(state.get("outputs") or {}).get(edge["source"], {}),
        )
        if not _edge_allows(edge.get("when") or "success", src_result):
            allowed = False
            if src in ("failed", "skipped"):
                blocked = True
    if allowed:
        return True, ""
    return False, "skipped" if blocked else "gated"


async def run_with_langgraph(
    spec: FlowSpec,
    executors: dict[str, NodeExecutor],
    run_input: dict[str, Any],
    ctx: RunContext,
    *,
    checkpointer: MemorySaver | None = None,
    seed: dict[str, dict[str, Any]] | None = None,
    only: set[str] | None = None,
    resume: dict[str, Any] | None = None,
) -> FlowResult:
    """用 LangGraph 跑一张编排图。

    seed：上次运行里"已成功"的节点输出。命中的节点直接复用，不重复调工具/模型。
          ——这是"从失败处重跑"和"单节点试跑"共用的一件底层能力。
    only：只执行这些节点（单节点试跑用）。其它节点有 seed 就复用，没 seed 就标 skipped，
          避免"试一个节点顺手把整张图跑一遍"。
    """
    seed = seed or {}
    t0 = time.monotonic()
    nodes = [n.model_dump() for n in spec.nodes]
    edges = [e.model_dump() for e in spec.edges]
    layer_of = {nid: idx for idx, layer in enumerate(layers(spec)) for nid in layer}
    deps_of: dict[str, list[dict[str, Any]]] = {n["id"]: [] for n in nodes}
    for e in edges:
        deps_of.setdefault(e["target"], []).append({"source": e["source"], "when": e.get("when") or "success"})

    sem = asyncio.Semaphore(max(1, int(spec.limits.max_concurrency)))
    max_seconds = float(spec.limits.max_seconds)

    graph: StateGraph = StateGraph(FlowState)

    for node in nodes:
        node_id = node["id"]
        deps = deps_of.get(node_id, [])

        async def run_node(state: FlowState, _n=node, _deps=deps) -> dict[str, Any]:
            nid = _n["id"]
            started = time.monotonic()
            ok_to_run, blocked_status = _gate(nid, _deps, state)

            def step(status: str, output: dict[str, Any] | None = None, error: str = "") -> dict[str, Any]:
                return {
                    "node_id": nid,
                    "node_type": _n["type"],
                    "layer": layer_of.get(nid, 0),
                    "status": status,
                    "output": output or {},
                    "error": error,
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                }

            cached = seed.get(nid)
            if cached is not None and (only is None or nid not in only):
                # 复用上次成功的输出：不重跑工具/模型，省时间也省钱
                return {
                    "status": {nid: "ok"},
                    "outputs": {nid: cached},
                    "steps": [step("ok", cached, "复用上次运行结果")],
                }

            if only is not None and nid not in only and cached is None:
                return {
                    "status": {nid: "skipped"},
                    "outputs": {nid: {}},
                    "steps": [step("skipped", {}, "本轮只执行指定节点")],
                }

            if not ok_to_run:
                reason = "上游未成功，按边条件跳过" if blocked_status == "skipped" else "条件不满足，跳过此节点"
                return {
                    "status": {nid: blocked_status},
                    "outputs": {nid: {}},
                    "steps": [step(blocked_status, {}, reason)],
                }

            if (time.monotonic() - t0) > max_seconds:
                return {
                    "status": {nid: "skipped"},
                    "outputs": {nid: {}},
                    "steps": [step("skipped", {}, f"超出总时长预算 {max_seconds}s")],
                }

            upstream = {}
            for dep in _deps:
                src = dep["source"]
                src_status = (state.get("status") or {}).get(src, "missing")
                if src_status == "ok":
                    upstream[src] = (state.get("outputs") or {}).get(src, {})
                else:
                    # 把"上游没成功"这个事实也传下去，汇合节点才能分清"通过"和"没跑"
                    upstream[src] = {
                        "__status__": src_status,
                        "__error__": (state.get("errors") or {}).get(src, ""),
                    }

            executor = executors.get(_n["type"])
            if executor is None:
                err = f"未知节点类型：{_n['type']}"
                return {
                    "status": {nid: "failed"},
                    "outputs": {nid: {}},
                    "errors": {nid: err},
                    "steps": [step("failed", {}, err)],
                }

            try:
                async with sem:
                    # 剩余预算当节点超时：LangGraph 的调度不替我们管时间预算，
                    # 一个节点卡住就会拖垮整次运行（真机撞到过）
                    output = await asyncio.wait_for(
                        executor(_n, upstream, state.get("input") or {}, ctx),
                        timeout=max(0.1, ctx.left_seconds()),
                    )
            except GraphInterrupt:
                # 人工卡点：这是"暂停"，不是失败。必须原样抛给 LangGraph 写 checkpoint，
                # 被下面的 except Exception 抓住就等于把卡点变成了错误（真机必踩）
                raise
            except TimeoutError:
                err = "节点超时（超出剩余时间预算）"
                return {
                    "status": {nid: "failed"},
                    "outputs": {nid: {}},
                    "errors": {nid: err},
                    "steps": [step("failed", {}, err)],
                }
            except Exception as exc:  # 单节点失败不炸整张图：交给门控向下传播
                err = str(exc) or exc.__class__.__name__
                return {
                    "status": {nid: "failed"},
                    "outputs": {nid: {}},
                    "errors": {nid: err},
                    "steps": [step("failed", {}, err)],
                }

            return {
                "status": {nid: "ok"},
                "outputs": {nid: output or {}},
                "steps": [step("ok", output or {})],
            }

        graph.add_node(node_id, run_node)

    # 静态边：条件在节点入口判定（见 _gate），这里只表达"谁依赖谁"。
    #
    # 关键点：多上游必须合成一条 add_edge([s1,s2,...], target)。
    # 若逐个 add_edge，LangGraph 会在每个上游完成的 superstep 各触发一次目标节点，
    # 结果同一个汇合/Agent 节点被跑了多遍（真机上 Agent 跑了两遍、白烧一次模型调用）。
    targets: dict[str, set[str]] = {n["id"]: set() for n in nodes}
    sources: set[str] = set()
    deps_of_target: dict[str, list[str]] = {}
    for e in edges:
        sources.add(e["target"])
        targets.setdefault(e["source"], set()).add(e["target"])
        deps_of_target.setdefault(e["target"], []).append(e["source"])

    for target_id, srcs in deps_of_target.items():
        unique = sorted(set(srcs))
        graph.add_edge(unique[0] if len(unique) == 1 else unique, target_id)

    roots = [n["id"] for n in nodes if n["id"] not in sources] or [nodes[0]["id"]]
    for root in roots:
        graph.add_edge(START, root)
    for node in nodes:
        if not targets.get(node["id"]):
            graph.add_edge(node["id"], END)

    compiled = graph.compile(checkpointer=checkpointer or MemorySaver())
    config = {
        "recursion_limit": max(25, len(nodes) * 3),
        # 一次运行 = 一个 thread；审批通过后用同一个 thread_id 恢复
        "configurable": {"thread_id": ctx.run_id},
    }
    # 恢复时传 Command(resume=...)：LangGraph 从卡住的节点继续，已完成的节点不会重跑
    payload: Any = (
        Command(resume=resume)
        if resume is not None
        else {"input": run_input, "outputs": {}, "status": {}, "errors": {}, "steps": []}
    )
    final = await compiled.ainvoke(payload, config=config)

    interrupts = final.get("__interrupt__") or ()
    paused = None
    if interrupts:
        val = getattr(interrupts[0], "value", None) or {}
        paused = val if isinstance(val, dict) else {"value": val}

    steps = [
        NodeResult(
            node_id=s["node_id"],
            node_type=s["node_type"],
            layer=s["layer"],
            status=s["status"],
            output=s.get("output") or {},
            error=s.get("error") or "",
            elapsed_ms=s.get("elapsed_ms", 0),
            seq=i,
        )
        for i, s in enumerate(sorted(final.get("steps") or [], key=lambda x: (x["layer"], x["node_id"])))
    ]
    elapsed = int((time.monotonic() - t0) * 1000)
    failed = sum(1 for s in steps if s.status == "failed")
    ok = sum(1 for s in steps if s.status == "ok")
    if paused is not None:
        # 暂停不是失败：既不算 succeeded 也不算 failed
        status = "waiting"
    else:
        status = "succeeded" if failed == 0 else ("partial" if ok else "failed")
    by_id = {s.node_id: s for s in steps}
    spec_dict = spec.model_dump()
    target = spec_dict.get("output") or _default_output(spec_dict, by_id)
    output = by_id[target].output if target in by_id and by_id[target].status == "ok" else {}
    if paused is not None:
        output = {}
    return FlowResult(status=status, output=output, steps=steps, elapsed_ms=elapsed, pending=paused)
