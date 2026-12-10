"""告警规则与事件的管理接口。

状态机（HLD 不变量 7：告警必须有状态与责任人）：
    触发 → open（无人认领）
    有人认领 → ack（owner = 认领人）
    处理完 → closed（closed_by）
    评估器只对"没有 open/ack 事件"的规则触发，事件不关掉就不再刷屏。

规则删除不级联删事件：历史告警是排障证据（rule_name 已冗余快照）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import AlertEvent, AlertRule
from eap.errors import InvalidRequest, NotFound
from eap.observability import window_metrics
from eap.observability.audit_db import record as record_audit
from eap.security.rbac import Identity, require_permission

router = APIRouter(prefix="/v1/admin/alerts", tags=["alerts"])

WINDOW_BOUNDS = (60, 86400)  # 1 分钟 ~ 1 天


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _rule_out(r: AlertRule) -> dict[str, Any]:
    return {
        "id": r.id,
        "name": r.name,
        "metric": r.metric,
        "threshold": r.threshold,
        "window_s": r.window_s,
        "min_calls": r.min_calls,
        "filter_vendor": r.filter_vendor,
        "filter_model": r.filter_model,
        "filter_agent": r.filter_agent,
        "filter_app": r.filter_app,
        "enabled": r.enabled,
        "notify": r.notify,
        "created_by": r.created_by,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def _event_out(e: AlertEvent) -> dict[str, Any]:
    return {
        "id": e.id,
        "rule_id": e.rule_id,
        "rule_name": e.rule_name,
        "metric": e.metric,
        "metric_label": window_metrics.METRIC_LABELS.get(e.metric, e.metric),
        "threshold": e.threshold,
        "value": e.value,
        "sample_calls": e.sample_calls,
        "window_s": e.window_s,
        "state": e.state,
        "owner": e.owner,
        "trace_id": e.trace_id,
        "detail": e.detail,
        "created_at": e.created_at.isoformat() if e.created_at else None,
        "ack_at": e.ack_at.isoformat() if e.ack_at else None,
        "ack_by": e.ack_by,
        "closed_at": e.closed_at.isoformat() if e.closed_at else None,
        "closed_by": e.closed_by,
    }


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=96)
    metric: str = Field(description="error_rate / p95_ms / calls_per_min / cost_per_call")
    threshold: float = Field(gt=0)
    window_s: int = Field(default=300, ge=WINDOW_BOUNDS[0], le=WINDOW_BOUNDS[1])
    min_calls: int = Field(default=5, ge=1, le=10_000)
    filter_vendor: str = Field(default="", max_length=64)
    filter_model: str = Field(default="", max_length=96)
    filter_agent: str = Field(default="", max_length=64)
    filter_app: str = Field(default="", max_length=64)
    enabled: bool = True
    notify: bool = True


class RulePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=96)
    threshold: float | None = Field(default=None, gt=0)
    window_s: int | None = Field(default=None, ge=WINDOW_BOUNDS[0], le=WINDOW_BOUNDS[1])
    min_calls: int | None = Field(default=None, ge=1, le=10_000)
    enabled: bool | None = None
    notify: bool | None = None


def _validate_metric(metric: str) -> None:
    if metric not in window_metrics.METRICS:
        raise InvalidRequest(f"metric 只支持 {window_metrics.METRICS}")


@router.get("/rules")
async def list_rules(
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:alert:read")),
) -> dict[str, Any]:
    rows = (await session.execute(select(AlertRule).order_by(AlertRule.created_at.desc()))).scalars().all()
    return {"rules": [_rule_out(r) for r in rows]}


@router.post("/rules")
async def create_rule(
    body: RuleIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:alert:write")),
) -> dict[str, Any]:
    _validate_metric(body.metric)
    rule = AlertRule(
        id=uuid.uuid4().hex,
        name=body.name,
        metric=body.metric,
        threshold=body.threshold,
        window_s=body.window_s,
        min_calls=body.min_calls,
        filter_vendor=body.filter_vendor.strip(),
        filter_model=body.filter_model.strip(),
        filter_agent=body.filter_agent.strip(),
        filter_app=body.filter_app.strip(),
        enabled=body.enabled,
        notify=body.notify,
        created_by=identity.user_id,
    )
    session.add(rule)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="alert.rule.create",
        actor=identity.user_id,
        subject=rule.id,
        outcome="ok",
        detail={"metric": rule.metric, "threshold": rule.threshold, "window_s": rule.window_s},
    )
    return _rule_out(rule)


@router.patch("/rules/{rule_id}")
async def patch_rule(
    rule_id: str,
    body: RulePatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:alert:write")),
) -> dict[str, Any]:
    rule = await session.get(AlertRule, rule_id)
    if rule is None:
        raise NotFound("告警规则不存在")
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "metric" in changes:
        _validate_metric(changes["metric"])
    for k, v in changes.items():
        setattr(rule, k, v)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="alert.rule.update",
        actor=identity.user_id,
        subject=rule_id,
        outcome="ok",
        detail=changes,
    )
    return _rule_out(rule)


@router.delete("/rules/{rule_id}")
async def delete_rule(
    rule_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:alert:write")),
) -> dict[str, str]:
    rule = await session.get(AlertRule, rule_id)
    if rule is None:
        raise NotFound("告警规则不存在")
    await session.delete(rule)
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="alert.rule.delete",
        actor=identity.user_id,
        subject=rule_id,
        outcome="ok",
        detail={"name": rule.name},
    )
    return {"ok": "true"}


@router.get("/events")
async def list_events(
    state: str = Query(default="", description="open / ack / closed，空=全部"),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:alert:read")),
) -> dict[str, Any]:
    stmt = select(AlertEvent).order_by(AlertEvent.created_at.desc()).limit(limit)
    if state:
        if state not in ("open", "ack", "closed"):
            raise InvalidRequest("state 只支持 open / ack / closed")
        stmt = stmt.where(AlertEvent.state == state)
    rows = (await session.execute(stmt)).scalars().all()
    counts = dict(
        (await session.execute(select(AlertEvent.state, func.count(AlertEvent.id)).group_by(AlertEvent.state))).all()
    )
    return {
        "events": [_event_out(e) for e in rows],
        "counts": {"open": counts.get("open", 0), "ack": counts.get("ack", 0), "closed": counts.get("closed", 0)},
    }


@router.post("/events/{event_id}/ack")
async def ack_event(
    event_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:alert:write")),
) -> dict[str, Any]:
    """认领：事件从 open → ack，责任人 = 当前用户。open 才能认领。"""
    event = await session.get(AlertEvent, event_id)
    if event is None:
        raise NotFound("告警事件不存在")
    if event.state != "open":
        raise InvalidRequest(f"事件状态为 {event.state}，只有 open 事件可以认领")
    event.state = "ack"
    event.owner = identity.user_id
    event.ack_at = _utcnow()
    event.ack_by = identity.user_id
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="alert.event.ack",
        actor=identity.user_id,
        subject=event_id,
        outcome="ok",
        detail={"rule": event.rule_name, "trace_id": event.trace_id},
    )
    return _event_out(event)


@router.post("/events/{event_id}/close")
async def close_event(
    event_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:alert:write")),
) -> dict[str, Any]:
    """关闭：ack → closed（处理完成）。closed 之后规则可再次触发。"""
    event = await session.get(AlertEvent, event_id)
    if event is None:
        raise NotFound("告警事件不存在")
    if event.state == "closed":
        raise InvalidRequest("事件已关闭")
    if event.state == "open":
        # 直接关闭允许（偶发抖动不用两步走），但责任人仍要留下
        event.owner = identity.user_id
        event.ack_at = _utcnow()
        event.ack_by = identity.user_id
    event.state = "closed"
    event.closed_at = _utcnow()
    event.closed_by = identity.user_id
    await session.commit()
    await record_audit(
        request.app.state.sessionmaker,
        kind="alert.event.close",
        actor=identity.user_id,
        subject=event_id,
        outcome="ok",
        detail={"rule": event.rule_name, "value": event.value},
    )
    return _event_out(event)
