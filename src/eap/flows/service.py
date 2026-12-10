"""编排服务：发布版本、执行、落库。

三条不变量：

1. **发布不可变**：publish 时把 spec 复制成 published_spec，并把 version+1。
   之后再改草稿不影响已发布的图——运行记录必须能对应到"当时那张图"。
2. **运行一定留痕**：FlowRun 一行 + 每个节点一行 FlowStep（含输入输出与耗时）。
   没有 step 的协同没法排查，也没法说清"到底哪一步错了"。
3. **失败是结果，不是异常**：节点失败让 run 变成 failed/partial 并正常返回，
   不往上抛 500——用户要看的是"哪一步为什么失败"，而不是一个堆栈。
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..db.models import Approval, Flow, FlowRun, FlowStep
from ..errors import InvalidRequest, NotFound
from ..observability.content import record_content
from ..settings import Settings
from .executors import build_executors
from .runner import FlowRunner, RunContext
from .spec import parse_spec


async def publish(session: AsyncSession, flow: Flow) -> Flow:
    """发布当前草稿：校验 → 版本 +1 → 快照。"""
    spec = parse_spec(flow.spec or {})  # 校验失败抛 ValueError，接口层转 400
    flow.published_spec = spec.model_dump()
    flow.version = (flow.version or 0) + 1
    flow.status = "published"
    flow.published_at = datetime.now(UTC)
    await session.commit()
    return flow


async def run_flow(
    session: AsyncSession,
    sm: async_sessionmaker[AsyncSession],
    settings: Settings,
    flow: Flow,
    *,
    run_input: dict[str, Any],
    user_id: str,
    authorization: str,
    trace_id: str = "",
    mode: str = "run",
    parent_run_id: str = "",
    seed: dict[str, dict[str, Any]] | None = None,
    only: set[str] | None = None,
) -> tuple[FlowRun, list[FlowStep]]:
    if flow.status != "published" or not flow.published_spec:
        raise InvalidRequest("流程未发布：先发布版本再运行（运行必须可复现）")

    run_id = f"fr_{uuid.uuid4().hex[:16]}"
    run = FlowRun(
        id=run_id,
        flow_id=flow.id,
        flow_version=flow.version,
        user_id=user_id,
        status="running",
        input=run_input,
        trace_id=trace_id,
        mode=mode,
        parent_run_id=parent_run_id,
    )
    session.add(run)
    await session.commit()

    runner = FlowRunner(build_executors(settings, sm))
    ctx = RunContext(run_id=run_id, trace_id=trace_id, user_id=user_id, authorization=authorization)
    steps: list[FlowStep] = []

    async def on_step(r) -> None:
        row = FlowStep(
            id=f"fs_{uuid.uuid4().hex[:16]}",
            run_id=run_id,
            node_id=r.node_id,
            node_type=r.node_type,
            layer=r.layer,
            seq=r.seq,
            status=r.status,
            input={},
            output=r.output or {},
            error=r.error,
            elapsed_ms=r.elapsed_ms,
        )
        session.add(row)
        steps.append(row)
        await session.commit()

    # 内容留存：编排的输入与输出同样要能在链路里看到。
    # 只留进出一前一后，不留中间节点的中间态（那属于运行追踪，不是链路）
    await record_content(
        sm,
        trace_id=trace_id,
        user_id=user_id,
        entry=f"flow:{flow.name}:{mode}",
        model_id="",
        role="user",
        text=json.dumps(run_input, ensure_ascii=False),
    )

    started = time.monotonic()
    from .hitl import get_checkpointer

    checkpointer = await get_checkpointer()  # 人工卡点必须先有持久化 checkpointer，否则重启即丢
    result = await runner.run(
        flow.published_spec,
        run_input,
        ctx,
        on_step=on_step,
        seed=seed,
        only=only,
        checkpointer=checkpointer,
    )

    if result.status == "waiting" and result.pending:
        run.status = "waiting"
        run.output = {}
        run.node_count = len(steps)
        run.ok_count = sum(1 for x in steps if x.status == "ok")
        run.elapsed_ms = int((time.monotonic() - started) * 1000)
        pending = result.pending
        approval = Approval(
            id=f"ap_{uuid.uuid4().hex[:16]}",
            kind="flow_gate",
            target=run.id,
            payload={
                "flow_id": flow.id,
                "flow_name": flow.name,
                "run_id": run.id,
                "node_id": pending.get("node_id", ""),
                "title": pending.get("title", ""),
                "reason": pending.get("reason", ""),
                "trace_id": trace_id,
            },
            reason=str(pending.get("reason") or pending.get("title") or "编排卡点"),
            status="pending",
            requested_by=user_id,
            trace_id=trace_id,
        )
        session.add(approval)
        await session.commit()
        return run, steps

    run.status = result.status
    run.output = result.output
    counts = result.counts()
    run.node_count = counts["node_count"]
    run.ok_count = counts["ok_count"]
    run.failed_count = counts["failed_count"]
    run.skipped_count = counts["skipped_count"]
    run.elapsed_ms = int((time.monotonic() - started) * 1000)
    run.finished_at = datetime.now(UTC)
    await record_content(
        sm,
        trace_id=trace_id,
        user_id=user_id,
        entry=f"flow:{flow.name}:{mode}",
        model_id="",
        role="assistant",
        text=str(result.output.get("text") or json.dumps(result.output, ensure_ascii=False)),
    )

    errors = [s.error for s in result.steps if s.status == "failed" and s.error]
    run.error = errors[0][:500] if errors else ""
    await session.commit()
    return run, steps


async def get_flow(session: AsyncSession, flow_id: str) -> Flow:
    flow = await session.get(Flow, flow_id)
    if flow is None:
        raise NotFound("流程不存在")
    return flow


async def latest_runs(session: AsyncSession, flow_id: str, limit: int = 10) -> list[FlowRun]:
    return (
        (
            await session.execute(
                select(FlowRun).where(FlowRun.flow_id == flow_id).order_by(FlowRun.started_at.desc()).limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def reusable_outputs(session: AsyncSession, run_id: str) -> tuple[dict[str, dict[str, Any]], dict[str, Any], str]:
    """取某次运行里"成功节点"的输出，供重跑/单节点试跑复用。

    返回 (seed, 上次的输入, 上次的版本)。
    只复用 ok 的节点：失败/跳过的节点本来就没有可用输出，复用它们等于把错误也传下去。
    """
    prev = await session.get(FlowRun, run_id)
    if prev is None:
        raise NotFound("运行记录不存在")
    rows = (
        (await session.execute(select(FlowStep).where(FlowStep.run_id == run_id).order_by(FlowStep.seq)))
        .scalars()
        .all()
    )
    seed = {r.node_id: (r.output or {}) for r in rows if r.status == "ok"}
    return seed, dict(prev.input or {}), prev.flow_version


async def resume_flow(
    session: AsyncSession,
    sm: Any,
    settings: Any,
    *,
    run: FlowRun,
    flow: Flow,
    decision: dict[str, Any],
    trace_id: str = "",
) -> tuple[FlowRun, list[FlowStep]]:
    """审批通过后从卡点继续：同一个 run、同一个 thread_id。

    关键点：这里**不重跑已完成的节点**（LangGraph 从 checkpoint 恢复），
    因此耗时只花在卡点之后的节点上，且上游数据与暂停时完全一致。
    """
    from .hitl import get_checkpointer

    if run.status != "waiting":
        raise InvalidRequest(f"运行不在等待状态（当前 {run.status}）")

    runner = FlowRunner(build_executors(settings, sm))
    ctx = RunContext(
        run_id=run.id,
        trace_id=trace_id or run.trace_id,
        user_id=run.user_id,
        authorization="",
    )
    ctx.deadline = time.monotonic() + float(flow.published_spec.get("limits", {}).get("max_seconds", 120))

    existing = {
        row.node_id
        for row in (
            await session.execute(select(FlowStep).where(FlowStep.run_id == run.id))
        ).scalars()
    }
    new_steps: list[FlowStep] = []

    async def on_step(r: Any) -> None:
        if r.node_id in existing:  # 恢复时已完成的节点不会重跑，但防御性去重
            return
        existing.add(r.node_id)
        row = FlowStep(
            id=f"fs_{uuid.uuid4().hex[:16]}",
            run_id=run.id,
            node_id=r.node_id,
            node_type=r.node_type,
            layer=r.layer,
            seq=r.seq,
            status=r.status,
            input={},
            output=r.output or {},
            error=r.error,
            elapsed_ms=r.elapsed_ms,
        )
        session.add(row)
        new_steps.append(row)
        await session.commit()

    started = time.monotonic()
    checkpointer = await get_checkpointer()
    run.status = "running"
    await session.commit()

    result = await runner.run(
        flow.published_spec,
        {},
        ctx,
        on_step=on_step,
        checkpointer=checkpointer,
        resume=decision,
    )

    run.status = result.status
    run.output = result.output
    counts = result.counts()
    run.node_count = counts["node_count"]
    run.ok_count = counts["ok_count"]
    run.failed_count = counts["failed_count"]
    run.skipped_count = counts["skipped_count"]
    run.elapsed_ms = (run.elapsed_ms or 0) + int((time.monotonic() - started) * 1000)
    run.finished_at = datetime.now(UTC)
    errors = [x.error for x in result.steps if x.status == "failed" and x.error]
    run.error = errors[0][:500] if errors else ""
    await session.commit()
    return run, new_steps
