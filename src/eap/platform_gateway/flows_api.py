"""服务编排 API：图的 CRUD、发布、运行、运行记录。

为什么编排图要单独一套接口，而不是塞进对话：
  对话是"人对模型说一句话"，编排是"系统对系统跑一张图"。
  前者的失败是"答得不好"，后者的失败是"第 3 步拿不到第 1 步的结果"——
  两者的排查方式、权限要求、审计口径都不一样。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.base import get_session
from eap.db.models import Approval, Flow, FlowRun, FlowStep, User
from eap.errors import Conflict, Forbidden, InvalidRequest, NotFound
from eap.flows.service import (
    get_flow,
    latest_runs,
    publish,
    resume_flow,
    reusable_outputs,
    run_flow,
)
from eap.flows.spec import parse_spec, summarize
from eap.observability.tracing import current_trace_id
from eap.security import Identity
from eap.security.rbac import require_permission

router = APIRouter(prefix="/v1", tags=["flows"])

AdminRead = Depends(require_permission("admin:flow:read"))
AdminWrite = Depends(require_permission("admin:flow:write"))


class FlowIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=64)
    description: str = Field("", max_length=256)
    spec: dict[str, Any]


class FlowPatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=64)
    description: str | None = Field(None, max_length=256)
    spec: dict[str, Any] | None = None


class RerunIn(BaseModel):
    """重跑参数：input 为空则沿用上次运行的输入。"""
    input: dict[str, Any] = Field(default_factory=dict)


class NodeTestIn(BaseModel):
    """单节点试跑：run_id 指向"拿哪次运行的上游输出"。"""
    run_id: str = ""
    input: dict[str, Any] = Field(default_factory=dict)


class RunIn(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)


def _flow_dict(f: Flow) -> dict[str, Any]:
    spec = f.published_spec or f.spec or {}
    return {
        "id": f.id,
        "name": f.name,
        "description": f.description,
        "status": f.status,
        "version": f.version,
        "published_at": f.published_at.isoformat() if f.published_at else None,
        "updated_at": f.updated_at.isoformat() if f.updated_at else None,
        "summary": summarize(spec) if spec else {},
        "spec": f.spec,
        "published_spec": f.published_spec,
    }


@router.get("/flows")
async def list_flows(
    identity: Identity = AdminRead,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    rows = (await session.execute(select(Flow).order_by(Flow.updated_at.desc()))).scalars().all()
    return {"items": [{**_flow_dict(f), "spec": None, "published_spec": None} for f in rows]}


@router.post("/flows")
async def create_flow(
    body: FlowIn,
    identity: Identity = AdminWrite,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        spec = parse_spec(body.spec, strict=False).model_dump()
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc
    if (await session.execute(select(Flow).where(Flow.name == body.name))).scalar_one_or_none() is not None:
        raise Conflict(f"流程名已存在：{body.name}")

    row = Flow(
        id=f"flow_{uuid.uuid4().hex[:16]}",
        name=body.name.strip(),
        description=body.description.strip(),
        spec=spec,
        status="draft",
        version=0,
        owner_user_id=identity.user_id,
    )
    session.add(row)
    await session.commit()
    return {"ok": True, "item": _flow_dict(row)}


@router.get("/flows/{flow_id}")
async def flow_detail(
    flow_id: str,
    identity: Identity = AdminRead,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    flow = await get_flow(session, flow_id)
    runs = await latest_runs(session, flow_id, limit=5)
    return {
        "item": _flow_dict(flow),
        "runs": [
            {"id": r.id, "status": r.status, "started_at": r.started_at.isoformat(), "elapsed_ms": r.elapsed_ms}
            for r in runs
        ],
    }


@router.patch("/flows/{flow_id}")
async def update_flow(
    flow_id: str,
    body: FlowPatch,
    identity: Identity = AdminWrite,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    flow = await get_flow(session, flow_id)
    if body.name is not None:
        flow.name = body.name.strip()
    if body.description is not None:
        flow.description = body.description.strip()
    if body.spec is not None:
        try:
            flow.spec = parse_spec(body.spec, strict=False).model_dump()
        except ValueError as exc:
            raise InvalidRequest(str(exc)) from exc
        # 改了草稿就退回 draft 状态：已发布版本仍然可运行，但界面上要提示"有新草稿未发布"
        if flow.version > 0:
            flow.status = "draft"
    await session.commit()
    return {"ok": True, "item": _flow_dict(flow)}


@router.post("/flows/{flow_id}/publish")
async def publish_flow(
    flow_id: str,
    identity: Identity = AdminWrite,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    flow = await get_flow(session, flow_id)
    try:
        flow = await publish(session, flow)
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc
    return {"ok": True, "version": flow.version, "item": _flow_dict(flow)}


@router.post("/flows/{flow_id}/run")
async def run(
    flow_id: str,
    body: RunIn,
    request: Request,
    identity: Identity = AdminWrite,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    flow = await get_flow(session, flow_id)
    authorization = request.headers.get("authorization", "")
    run_row, steps = await run_flow(
        session,
        request.app.state.sessionmaker,
        request.app.state.settings,
        flow,
        run_input=body.input,
        user_id=identity.user_id,
        authorization=authorization,
        trace_id=current_trace_id(),
    )
    return _run_payload(run_row, steps)


@router.post("/flows/{flow_id}/runs/{run_id}/rerun")
async def rerun(
    flow_id: str,
    run_id: str,
    body: RerunIn,
    request: Request,
    identity: Identity = AdminWrite,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """从某次运行继续跑：已成功的节点直接复用输出，失败的及其下游重跑。

    为什么不是"整条重跑"：一单要跑 6~10 秒，其中工具调用占大头；
    重跑时把已成功的结果当输入喂回去，既省时间也省模型钱，且结果仍可复现
    （同一输入 + 同一版本 + 同一份上游输出）。
    """
    flow = await get_flow(session, flow_id)
    seed, prev_input, _version = await reusable_outputs(session, run_id)
    run_row, steps = await run_flow(
        session,
        request.app.state.sessionmaker,
        request.app.state.settings,
        flow,
        run_input=body.input or prev_input,
        user_id=identity.user_id,
        authorization=request.headers.get("authorization", ""),
        trace_id=current_trace_id(),
        mode="rerun",
        parent_run_id=run_id,
        seed=seed,
    )
    return _run_payload(run_row, steps)


@router.post("/flows/{flow_id}/nodes/{node_id}/test")
async def test_node(
    flow_id: str,
    node_id: str,
    body: NodeTestIn,
    request: Request,
    identity: Identity = AdminWrite,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """单节点试跑：用上次运行的上游输出喂它，只执行这一个节点。

    调试时的真实问题是"我只改了这一步的提示词/参数，想知道这一步对不对"，
    整条重跑既慢又会被别处的失败干扰。
    """
    flow = await get_flow(session, flow_id)
    if not body.run_id:
        raise InvalidRequest("单节点试跑需要先有一次运行记录（用它的上游输出）")
    seed, prev_input, _version = await reusable_outputs(session, body.run_id)
    if node_id not in seed and body.run_id:
        # 允许试跑"上次失败"的节点：它的上游仍然要来自上次运行
        pass
    run_row, steps = await run_flow(
        session,
        request.app.state.sessionmaker,
        request.app.state.settings,
        flow,
        run_input=body.input or prev_input,
        user_id=identity.user_id,
        authorization=request.headers.get("authorization", ""),
        trace_id=current_trace_id(),
        mode="node_test",
        parent_run_id=body.run_id,
        seed=seed,
        only={node_id},
    )
    return _run_payload(run_row, steps)


@router.get("/flows/{flow_id}/runs")
async def flow_runs(
    flow_id: str,
    limit: int = Query(20, ge=1, le=100),
    identity: Identity = AdminRead,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await get_flow(session, flow_id)
    rows = await latest_runs(session, flow_id, limit=limit)
    return {
        "items": [
            {
                "id": r.id,
                "status": r.status,
                "version": r.flow_version,
                "mode": getattr(r, "mode", "run"),
                "parent_run_id": getattr(r, "parent_run_id", ""),
                "started_at": r.started_at.isoformat(),
                "elapsed_ms": r.elapsed_ms,
                "node_count": r.node_count,
                "failed_count": r.failed_count,
                "error": r.error,
            }
            for r in rows
        ]
    }


@router.get("/flow-runs/{run_id}")
async def run_detail(
    run_id: str,
    identity: Identity = AdminRead,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    run_row = await session.get(FlowRun, run_id)
    if run_row is None:
        raise NotFound("运行记录不存在")
    steps = (
        (
            await session.execute(
                select(FlowStep).where(FlowStep.run_id == run_id).order_by(FlowStep.seq.asc())
            )
        )
        .scalars()
        .all()
    )
    payload = _run_payload(run_row, steps)
    payload["run"]["flow_id"] = run_row.flow_id
    payload["run"]["input"] = run_row.input
    payload["run"]["started_at"] = run_row.started_at.isoformat()
    payload["run"]["finished_at"] = run_row.finished_at.isoformat() if run_row.finished_at else None
    return payload


def _run_payload(run_row: FlowRun, steps: list[FlowStep]) -> dict[str, Any]:
    """运行结果统一返回体：三个入口（run / rerun / node_test）用同一份结构。"""
    return {
        "ok": run_row.status in ("succeeded", "partial"),
        "run": {
            "id": run_row.id,
            "status": run_row.status,
            "version": run_row.flow_version,
            "mode": getattr(run_row, "mode", "run"),
            "trace_id": getattr(run_row, "trace_id", ""),
            "parent_run_id": getattr(run_row, "parent_run_id", ""),
            "elapsed_ms": run_row.elapsed_ms,
            "node_count": run_row.node_count,
            "ok_count": run_row.ok_count,
            "failed_count": run_row.failed_count,
            "skipped_count": run_row.skipped_count,
            "output": run_row.output,
            "error": run_row.error,
        },
        "steps": [
            {
                "node_id": s.node_id,
                "type": s.node_type,
                "layer": s.layer,
                "seq": s.seq,
                "status": s.status,
                "elapsed_ms": s.elapsed_ms,
                "output": s.output,
                "error": s.error,
            }
            for s in steps
        ],
    }


class GateDecideIn(BaseModel):
    approve: bool = True
    note: str = Field(default="", max_length=500)


@router.post("/flows/runs/{run_id}/gate")
async def decide_gate(
    run_id: str,
    body: GateDecideIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:approval:decide")),
) -> dict:
    """审批编排卡点。

    通过 → 从卡点继续（同一个 run / thread_id，已完成的节点不重跑）。
    驳回 → 运行终止，状态 rejected，不继续执行。

    铁律：审批人 != 发起运行的人（超管也不例外）——否则"卡点"只是自娱自乐。
    """
    run = await session.get(FlowRun, run_id)
    if run is None:
        raise NotFound(f"运行记录不存在：{run_id}")
    if run.status != "waiting":
        raise Conflict(f"该运行不在等待审批状态（当前 {run.status}）")

    approval = (
        await session.execute(
            select(Approval)
            .where(Approval.target == run_id, Approval.kind == "flow_gate", Approval.status == "pending")
            .order_by(Approval.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if approval is None:
        raise Conflict("找不到待审的卡点记录")

    if approval.requested_by == identity.user_id:
        raise Forbidden("不能审批自己发起的运行（请让其他审批人处理）")

    decider = await session.get(User, identity.user_id)
    approval.status = "approved" if body.approve else "rejected"
    approval.decided_by = identity.user_id
    approval.decided_name = (decider.display_name if decider else "") or identity.user_id
    approval.decided_at = datetime.now(UTC)
    approval.decision_note = body.note
    await session.commit()

    if not body.approve:
        run.status = "rejected"
        run.error = f"人工审批驳回：{body.note or '未填写原因'}"
        run.finished_at = datetime.now(UTC)
        await session.commit()
        gone_steps = (
            (await session.execute(select(FlowStep).where(FlowStep.run_id == run_id).order_by(FlowStep.seq)))
            .scalars()
            .all()
        )
        return {"ok": True, "approved": False, **_run_payload(run, list(gone_steps))}

    flow = await get_flow(session, run.flow_id)
    updated, _new_steps = await resume_flow(
        session,
        request.app.state.sessionmaker,
        request.app.state.settings,
        run=run,
        flow=flow,
        decision={"approved": True, "by": identity.user_id, "note": body.note},
        trace_id=current_trace_id(),
    )
    all_steps = (
        (await session.execute(select(FlowStep).where(FlowStep.run_id == run_id).order_by(FlowStep.seq)))
        .scalars()
        .all()
    )
    return {"ok": True, "approved": True, **_run_payload(updated, list(all_steps))}
