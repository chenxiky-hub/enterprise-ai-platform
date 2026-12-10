"""编排执行器：按拓扑层并行跑图。

三条与"敢不敢用"直接相关的设计：

1. **按层并行，层内并发受 max_concurrency 限制**。
   串行跑 6 个节点要 6 倍时间；而无限并发会把上游打挂——限额写在图里，不靠环境。
2. **失败向下传播，不静默继续**。
   某节点失败后，依赖它的节点标 skipped（而不是拿空输入硬跑），
   否则下游会"基于不存在的输入"给出看起来正常的答案——那是幻觉的温床。
3. **每一步都留痕**：输入、输出、耗时、失败原因。
   没有 step 记录的多 Agent 协同，出问题只能靠猜。
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .spec import FlowSpec

# 节点执行器签名：(node, upstream_outputs, run_input, ctx) -> output dict
NodeExecutor = Callable[[dict[str, Any], dict[str, Any], dict[str, Any], "RunContext"], Awaitable[dict[str, Any]]]


@dataclass
class RunContext:
    """执行上下文：跨节点共享的只读信息（身份、trace、超时预算）。"""

    run_id: str
    trace_id: str
    user_id: str
    authorization: str = ""
    deadline: float = 0.0  # monotonic 截止时间
    extra: dict[str, Any] = field(default_factory=dict)

    def left_seconds(self) -> float:
        return max(0.0, self.deadline - time.monotonic()) if self.deadline else 1e9


@dataclass
class NodeResult:
    node_id: str
    node_type: str
    layer: int
    status: str  # ok / failed / skipped
    output: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    elapsed_ms: int = 0
    seq: int = 0


@dataclass
class FlowResult:
    status: str  # succeeded / failed / partial / waiting（等待人工审批）
    output: dict[str, Any]
    steps: list[NodeResult]
    elapsed_ms: int
    # 暂停时给出"卡在哪个节点、等谁批"，让调用方能直接建审批单
    pending: dict[str, Any] | None = None

    def counts(self) -> dict[str, int]:
        return {
            "node_count": len(self.steps),
            "ok_count": sum(1 for s in self.steps if s.status == "ok"),
            "failed_count": sum(1 for s in self.steps if s.status == "failed"),
            "skipped_count": sum(1 for s in self.steps if s.status in ("skipped", "gated")),
        }


def _edge_allows(when: str, src: NodeResult | None) -> bool:
    """边条件判定：决定下游节点该不该跑。"""
    if when == "always":
        return src is not None  # 上游被跳过时，always 也不该硬跑
    if src is None:
        return False
    if when == "success":
        return src.status == "ok"
    if when == "failure":
        return src.status == "failed"
    if when in ("true", "false"):
        return src.status == "ok" and str(src.output.get("branch", "")).lower() == when
    return False


class FlowRunner:
    def __init__(self, executors: dict[str, NodeExecutor]) -> None:
        self._executors = executors

    async def run(
        self,
        spec: dict[str, Any],
        run_input: dict[str, Any],
        ctx: RunContext,
        *,
        on_step: Callable[[NodeResult], Awaitable[None]] | None = None,
        seed: dict[str, dict[str, Any]] | None = None,
        only: set[str] | None = None,
        checkpointer: Any | None = None,
        resume: dict[str, Any] | None = None,
    ) -> FlowResult:
        """执行入口：本地委托给 LangGraph 引擎（graph_runner）。

        这个类保留是因为它是"编排语义"的公共出口：节点结果结构、边条件判定、
        默认输出选择都还在这里；换执行引擎不应该牵动调用方和测试。
        """
        from .graph_runner import run_with_langgraph
        from .spec import parse_spec

        # 执行层只做结构校验：能跑到这说明已经发布过（发布时做过完整校验），
        # 单测也会直接构造最小图来验证执行语义
        parsed = spec if isinstance(spec, FlowSpec) else parse_spec(spec, strict=False)
        ctx.deadline = time.monotonic() + float(parsed.limits.max_seconds)
        result = await run_with_langgraph(
            parsed,
            self._executors,
            run_input,
            ctx,
            checkpointer=checkpointer,
            seed=seed,
            only=only,
            resume=resume,
        )
        if on_step is not None:
            for step in result.steps:
                await on_step(step)
        return result


def _default_output(spec: dict[str, Any], results: dict[str, NodeResult]) -> str:
    """没有显式 output 时：取"跑成功的汇合点"，都不成功再退到最后一个成功节点。"""
    has_out = {e["source"] for e in spec.get("edges", [])}
    sinks = [n["id"] for n in spec["nodes"] if n["id"] not in has_out]
    for sid in sinks:
        if sid in results and results[sid].status == "ok":
            return sid
    ok = [nid for nid, r in results.items() if r.status == "ok"]
    return ok[-1] if ok else (sinks[0] if sinks else "")
