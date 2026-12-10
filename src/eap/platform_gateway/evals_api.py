"""评测门禁接口：golden 用例 CRUD + 触发评测 + 报告查询。

权限口径与告警一致（读/写二分）：
    admin:eval:read   查看用例与报告
    admin:eval:write  维护用例、触发评测

发布门禁不在本模块：它长在 agents_api.publish_version 的前置位置
（评测报告 trigger=gate 即门禁产物）。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import AgentDef, EvalCase, EvalRun
from eap.errors import InvalidRequest, NotFound
from eap.evals.runner import run_eval
from eap.security.rbac import Identity, require_permission

router = APIRouter(prefix="/v1/admin/evals", tags=["evals"])

LEVELS = ("L1", "L2")
SCORERS = ("exact", "contains", "llm")


def _case_out(c: EvalCase) -> dict[str, Any]:
    return {
        "id": c.id,
        "agent_name": c.agent_name,
        "name": c.name,
        "level": c.level,
        "scorer": c.scorer,
        "input": c.input,
        "expected": c.expected,
        "enabled": c.enabled,
        "created_by": c.created_by,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


def _run_out(r: EvalRun, *, with_detail: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": r.id,
        "agent_name": r.agent_name,
        "version": r.version,
        "trigger": r.trigger,
        "level": r.level,
        "status": r.status,
        "total": r.total,
        "passed": r.passed,
        "failed": r.failed,
        "pass_rate": round(r.pass_rate, 4),
        "duration_ms": r.duration_ms,
        "model_id": r.model_id,
        "created_by": r.created_by,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }
    if with_detail:
        out["detail"] = r.detail
    return out


class CaseIn(BaseModel):
    agent_name: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    level: str = Field(default="L2", description="L1（门禁冒烟）/ L2（全量回归）")
    scorer: str = Field(default="contains", description="exact / contains / llm")
    input: str = Field(min_length=1)
    expected: str = Field(default="")
    enabled: bool = True


class CasePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    level: str | None = None
    scorer: str | None = None
    input: str | None = Field(default=None, min_length=1)
    expected: str | None = None
    enabled: bool | None = None


def _validate_case_fields(level: str, scorer: str, expected: str) -> None:
    if level not in LEVELS:
        raise InvalidRequest(f"level 只支持 {LEVELS}")
    if scorer not in SCORERS:
        raise InvalidRequest(f"scorer 只支持 {SCORERS}")
    if scorer in ("exact", "contains") and not (expected or "").strip():
        raise InvalidRequest(f"scorer={scorer} 时 expected 不能为空（llm 判定也要填判定标准，但可后补）")


async def _case_or_404(session: AsyncSession, case_id: str) -> EvalCase:
    row = (await session.execute(select(EvalCase).where(EvalCase.id == case_id))).scalar_one_or_none()
    if row is None:
        raise NotFound("评测用例不存在")
    return row


@router.get("/cases")
async def list_cases(
    agent_name: str = Query(default="", max_length=64),
    level: str = Query(default="", description="空=全部；L1/L2"),
    session: AsyncSession = Depends(get_session),
    _identity: Identity = Depends(require_permission("admin:eval:read")),
) -> dict:
    stmt = select(EvalCase).order_by(EvalCase.agent_name, EvalCase.level, EvalCase.created_at)
    if agent_name:
        stmt = stmt.where(EvalCase.agent_name == agent_name)
    if level:
        stmt = stmt.where(EvalCase.level == level)
    rows = (await session.execute(stmt)).scalars().all()
    return {"items": [_case_out(c) for c in rows]}


@router.post("/cases")
async def create_case(
    body: CaseIn,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:eval:write")),
) -> dict:
    _validate_case_fields(body.level, body.scorer, body.expected)
    agent = (
        await session.execute(select(AgentDef).where(AgentDef.name == body.agent_name))
    ).scalar_one_or_none()
    if agent is None:
        raise NotFound(f"Agent 不存在：{body.agent_name}")
    row = EvalCase(
        id=f"ec_{uuid.uuid4().hex}",
        agent_name=body.agent_name,
        name=body.name,
        level=body.level,
        scorer=body.scorer,
        input=body.input,
        expected=body.expected,
        enabled=body.enabled,
        created_by=identity.user_id,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {"ok": True, "case": _case_out(row)}


@router.put("/cases/{case_id}")
async def update_case(
    case_id: str,
    body: CasePatch,
    session: AsyncSession = Depends(get_session),
    _identity: Identity = Depends(require_permission("admin:eval:write")),
) -> dict:
    row = await _case_or_404(session, case_id)
    data = body.model_dump(exclude_unset=True)
    level = data.get("level", row.level)
    scorer = data.get("scorer", row.scorer)
    expected = data.get("expected", row.expected)
    _validate_case_fields(level, scorer, expected)
    for k, v in data.items():
        setattr(row, k, v)
    await session.commit()
    await session.refresh(row)
    return {"ok": True, "case": _case_out(row)}


@router.delete("/cases/{case_id}")
async def delete_case(
    case_id: str,
    session: AsyncSession = Depends(get_session),
    _identity: Identity = Depends(require_permission("admin:eval:write")),
) -> dict:
    row = await _case_or_404(session, case_id)
    await session.delete(row)
    await session.commit()
    return {"ok": True}


class RunIn(BaseModel):
    agent_name: str = Field(min_length=1, max_length=64)
    level: str = Field(default="L2", description="评测级别：L1 / L2")


@router.post("/runs")
async def trigger_run(
    body: RunIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:eval:write")),
) -> dict:
    """手动触发一次评测：评测当前**已发布版本**（门禁才测候选版本）。"""
    if body.level not in LEVELS:
        raise InvalidRequest(f"level 只支持 {LEVELS}")
    agent = (
        await session.execute(select(AgentDef).where(AgentDef.name == body.agent_name))
    ).scalar_one_or_none()
    if agent is None:
        raise NotFound(f"Agent 不存在：{body.agent_name}")
    run = await run_eval(
        request.app.state.sessionmaker,
        request.app.state.settings,
        agent_name=body.agent_name,
        level=body.level,
        trigger="manual",
        user_id=identity.user_id,
        session=session,
    )
    return {"ok": True, "run": _run_out(run, with_detail=True)}


@router.get("/runs")
async def list_runs(
    agent_name: str = Query(default="", max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
    _identity: Identity = Depends(require_permission("admin:eval:read")),
) -> dict:
    stmt = select(EvalRun).order_by(EvalRun.created_at.desc()).limit(limit)
    if agent_name:
        stmt = stmt.where(EvalRun.agent_name == agent_name)
    rows = (await session.execute(stmt)).scalars().all()
    return {"items": [_run_out(r) for r in rows]}


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
    _identity: Identity = Depends(require_permission("admin:eval:read")),
) -> dict:
    row = (await session.execute(select(EvalRun).where(EvalRun.id == run_id))).scalar_one_or_none()
    if row is None:
        raise NotFound("评测报告不存在")
    return {"run": _run_out(row, with_detail=True)}
