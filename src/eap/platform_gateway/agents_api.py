"""Agent 管理：多 Agent 协同的角色配置。

设计取舍：
  * **工具白名单是硬约束** —— 这里存的是运行时过滤依据，不是提示词建议
  * **不能把最后一个启用的 Agent 停掉/删掉** —— 否则任务模式会静默失效
  * 改了立即生效（编排层每次执行都重新读库，不缓存）
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.agents import versioning
from eap.db import get_session
from eap.db.models import AgentDef, AgentVersion
from eap.errors import Conflict, InvalidRequest, NotFound
from eap.observability.audit_db import record as record_audit
from eap.security import Identity
from eap.security.rbac import require_permission

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["admin-agents"])

ROLES = ("planner", "executor", "reviewer")


class AgentIn(BaseModel):
    name: str = Field(pattern="^[a-z][a-z0-9_]{1,31}$", description="标识，如 purchase_analyst")
    display_name: str = Field(min_length=1, max_length=96)
    role: str = Field(default="executor")
    description: str = Field(default="", max_length=512)
    system_prompt: str = Field(default="", max_length=8000)
    allowed_tools: list[str] = Field(default_factory=list, description="空数组=不限制")
    max_rounds: int = Field(default=2, ge=1, le=5)
    enabled: bool = True
    sort_order: int = 0


class AgentPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=96)
    role: str | None = None
    description: str | None = Field(default=None, max_length=512)
    system_prompt: str | None = Field(default=None, max_length=8000)
    allowed_tools: list[str] | None = None
    max_rounds: int | None = Field(default=None, ge=1, le=5)
    enabled: bool | None = None
    sort_order: int | None = None


def _out(r: AgentDef) -> dict:
    try:
        tools = json.loads(r.allowed_tools or "[]")
    except ValueError:
        tools = []
    return {
        "name": r.name,
        "display_name": r.display_name,
        "role": r.role,
        "description": r.description,
        "system_prompt": r.system_prompt,
        "allowed_tools": tools,
        "max_rounds": r.max_rounds,
        "enabled": r.enabled,
        "sort_order": r.sort_order,
        "published_version": r.published_version or 0,
    }


async def _enabled_count(session: AsyncSession, exclude: str = "") -> int:
    stmt = select(func.count()).select_from(AgentDef).where(AgentDef.enabled.is_(True))
    if exclude:
        stmt = stmt.where(AgentDef.name != exclude)
    return int((await session.execute(stmt)).scalar_one())


@router.get("/admin/agents")
async def list_agents_admin(
    session: AsyncSession = Depends(get_session),
    # 读名册 = 看得见菜单就该看得成（以前错写成 write：
    # 计划员有 menu:agents 却 403 → 整个页面空白，且前端没提示）
    identity: Identity = Depends(require_permission("menu:agents")),
) -> dict:
    rows = (await session.execute(select(AgentDef))).scalars().all()
    items = [_out(r) for r in sorted(rows, key=lambda x: (x.sort_order, x.name))]
    return {"count": len(items), "items": items, "roles": list(ROLES)}


@router.post("/admin/agents")
async def create_agent(
    body: AgentIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:agent:write")),
) -> dict:
    if body.role not in ROLES:
        raise InvalidRequest(f"role 只能是 {ROLES}")
    exists = (await session.execute(select(AgentDef).where(AgentDef.name == body.name))).scalar_one_or_none()
    if exists is not None:
        raise Conflict(f"Agent 标识已存在：{body.name}")

    row = AgentDef(
        name=body.name,
        display_name=body.display_name,
        role=body.role,
        description=body.description,
        system_prompt=body.system_prompt,
        allowed_tools=json.dumps(body.allowed_tools, ensure_ascii=False),
        max_rounds=body.max_rounds,
        enabled=body.enabled,
        sort_order=body.sort_order,
    )
    session.add(row)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="agent.create",
        actor=identity.user_id,
        subject=body.name,
        outcome="ok",
        detail={"role": body.role, "tools": body.allowed_tools},
    )
    log.info("创建 Agent name=%s by=%s", body.name, identity.user_id)
    return {"ok": True, **_out(row)}


@router.patch("/admin/agents/{name}")
async def update_agent(
    name: str,
    body: AgentPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:agent:write")),
) -> dict:
    row = (await session.execute(select(AgentDef).where(AgentDef.name == name))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"Agent 不存在：{name}")

    if body.role is not None and body.role not in ROLES:
        raise InvalidRequest(f"role 只能是 {ROLES}")
    # 停用最后一个启用的 Agent → 任务模式会静默失效，必须拦住
    if body.enabled is False and row.enabled and await _enabled_count(session, exclude=name) == 0:
        raise Conflict("至少要保留一个启用的 Agent，否则任务模式不可用")

    for field in ("display_name", "role", "description", "system_prompt", "max_rounds", "enabled", "sort_order"):
        val = getattr(body, field)
        if val is not None:
            setattr(row, field, val)
    if body.allowed_tools is not None:
        row.allowed_tools = json.dumps(body.allowed_tools, ensure_ascii=False)

    await session.commit()

    # 每次改配置都留一个快照：证据链靠"自动"，不靠"记得点保存版本"
    try:
        _, created = await versioning.create_version(
            session, row, note="配置更新", created_by=identity.user_id
        )
        if created:
            log.info("Agent %s 配置变更 → 已生成新草稿版本", name)
    except Exception as exc:
        log.warning("生成 Agent 版本失败（不影响保存）：%s", exc)
    await record_audit(
        request.app.state.sessionmaker,
        kind="agent.update",
        actor=identity.user_id,
        subject=name,
        outcome="ok",
        detail={"enabled": row.enabled, "tools": body.allowed_tools},
    )
    return {
        "ok": True,
        **_out(row),
        "version_note": "配置已保存；如需生效请到「版本」里发布（编排只认已发布版本）",
    }


@router.delete("/admin/agents/{name}")
async def delete_agent(
    name: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:agent:write")),
) -> dict:
    row = (await session.execute(select(AgentDef).where(AgentDef.name == name))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"Agent 不存在：{name}")
    if row.enabled and await _enabled_count(session, exclude=name) == 0:
        raise Conflict("至少要保留一个启用的 Agent，否则任务模式不可用")

    await session.delete(row)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="agent.delete",
        actor=identity.user_id,
        subject=name,
        outcome="ok",
        detail={},
    )
    log.info("删除 Agent name=%s by=%s", name, identity.user_id)
    return {"ok": True, "name": name}

# ---------------------------------------------------------------- 版本管理


class VersionIn(BaseModel):
    note: str = Field("", max_length=300, description="变更说明（写清'为什么改'）")


async def _agent_or_404(session: AsyncSession, name: str) -> AgentDef:
    row = (await session.execute(select(AgentDef).where(AgentDef.name == name))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"Agent 不存在：{name}")
    return row


@router.get("/admin/agents/{name}/versions")
async def list_versions(
    name: str,
    identity: Identity = Depends(require_permission("menu:agents")),
    session: AsyncSession = Depends(get_session),
) -> dict:
    agent = await _agent_or_404(session, name)
    rows = (
        (
            await session.execute(
                select(AgentVersion).where(AgentVersion.agent_name == name).order_by(AgentVersion.version.desc())
            )
        )
        .scalars()
        .all()
    )
    return {
        "agent": name,
        "published_version": agent.published_version,
        "count": len(rows),
        "items": [
            {
                "id": v.id,
                "version": v.version,
                "status": v.status,
                "note": v.note,
                "created_by": v.created_by,
                "created_at": v.created_at.isoformat() if v.created_at else "",
                "hash": v.content_hash[:12],
                "snapshot": v.snapshot,
            }
            for v in rows
        ],
    }


@router.post("/admin/agents/{name}/versions")
async def create_version(
    name: str,
    body: VersionIn,
    identity: Identity = Depends(require_permission("admin:agent:write")),
    session: AsyncSession = Depends(get_session),
) -> dict:
    agent = await _agent_or_404(session, name)
    row, created = await versioning.create_version(
        session, agent, note=body.note, created_by=identity.user_id
    )
    return {
        "ok": True,
        "created": created,
        "version": row.version if row else 0,
        "note": "" if created else "内容与上一版相同，未新增版本",
    }


@router.post("/admin/agents/{name}/versions/{version_no}/publish")
async def publish_version(
    name: str,
    version_no: int,
    request: Request,
    identity: Identity = Depends(require_permission("admin:agent:write")),
    session: AsyncSession = Depends(get_session),
) -> dict:
    agent = await _agent_or_404(session, name)

    # ---- M2 评测门禁：发布前先跑 L1 冒烟用例，测的是候选版本的快照 ----
    # 没有 L1 用例时留档 total=0 的运行并放行（冷启动不拦死人）；
    # 有失败且 gate_fail_policy=block 时拒绝发布（409，报告里有失败明细）。
    gate_run: dict | None = None
    from eap.evals import run_gate

    gate, gate_passed = await run_gate(
        request.app.state.sessionmaker,
        session,
        request.app.state.settings,
        agent=agent,
        version_no=version_no,
        user_id=identity.user_id,
    )
    if gate is not None:
        gate_run = {
            "run_id": gate.id,
            "total": gate.total,
            "passed": gate.passed,
            "failed": gate.failed,
        }
        if not gate_passed and request.app.state.settings.eval.gate_fail_policy == "block":
            raise Conflict(
                f"发布被评测门禁拦截：L1 冒烟用例 {gate.passed}/{gate.total} 通过，"
                f"报告 {gate.id} 有失败明细（可设 EAP_EVAL__GATE_FAIL_POLICY=warn 临时放行）",
                details={"eval_run_id": gate.id},
            )

    try:
        row = await versioning.publish(session, agent, version_no)
    except ValueError as exc:
        raise NotFound(str(exc)) from exc
    await record_audit(
        session,
        kind="agent.version.publish",
        actor=identity.user_id,
        subject=f"{name}@v{version_no}",
        outcome="ok",
        detail={"version": version_no, "eval_run_id": gate_run["run_id"] if gate_run else ""},
    )
    return {"ok": True, "published_version": row.version, "eval_gate": gate_run}


@router.post("/admin/agents/{name}/versions/{version_no}/rollback")
async def rollback_version(
    name: str,
    version_no: int,
    identity: Identity = Depends(require_permission("admin:agent:write")),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """回滚 = 用旧快照生成一个新版本并发布（时间轴保持线性）。"""
    agent = await _agent_or_404(session, name)
    try:
        row = await versioning.rollback(session, agent, version_no, created_by=identity.user_id)
    except ValueError as exc:
        raise NotFound(str(exc)) from exc
    await record_audit(
        session,
        kind="agent.version.rollback",
        actor=identity.user_id,
        subject=f"{name}@v{version_no}",
        outcome="ok",
        detail={"from_version": version_no, "new_version": row.version},
    )
    return {"ok": True, "new_version": row.version, "published_version": agent.published_version}


@router.get("/admin/agents/{name}/versions/{a}/diff/{b}")
async def diff_versions(
    name: str,
    a: int,
    b: int,
    identity: Identity = Depends(require_permission("menu:agents")),
    session: AsyncSession = Depends(get_session),
) -> dict:
    rows = (
        (
            await session.execute(
                select(AgentVersion).where(
                    AgentVersion.agent_name == name, AgentVersion.version.in_([a, b])
                )
            )
        )
        .scalars()
        .all()
    )
    by_ver = {r.version: r for r in rows}
    if a not in by_ver or b not in by_ver:
        raise NotFound("版本不存在")
    return {
        "agent": name,
        "from": a,
        "to": b,
        "changes": versioning.diff(dict(by_ver[a].snapshot), dict(by_ver[b].snapshot)),
    }

