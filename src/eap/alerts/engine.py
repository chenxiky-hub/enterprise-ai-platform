"""监控告警引擎：周期评估规则 → 触发建事件 → 钉钉推送。

与配额告警（quotas）的分工：
    quotas.evaluate_alerts 是**记账时同步评估**（用量写进来顺手看一眼额度）；
    这里是**周期轮询评估**（错误率/延迟这类"没有新调用也在变化的指标"，
    只能在固定周期上算）。两套规则、两张表，不要合并。

告警为什么必须是有状态的（HLD 3.2 / 不变量 7）：
    只发消息的告警会退化成人人静音的噪音。事件表带 state（open/ack/closed）
    和 owner（责任人）：触发 → open，有人认领 → ack，处理完 → closed。
    同一规则存在 open/ack 事件时**不再重复建**——恢复通知是假需求，
    事件不关掉就说明问题没处理完。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.db.models import AlertEvent, AlertRule
from eap.observability import window_metrics
from eap.settings import get_settings

log = logging.getLogger(__name__)

# 事件 open 状态的集合：这些状态下规则不再重复触发
_ACTIVE_STATES = ("open", "ack")


def metric_value(snapshot: dict[str, Any], metric: str) -> float:
    """从指标快照里取规则关心的值。未知指标在这里报错，而不是静默比 0。"""
    if metric not in window_metrics.METRICS:
        raise ValueError(f"未知指标 {metric}，可选：{window_metrics.METRICS}")
    return float(snapshot[metric])


async def evaluate_once(
    sm: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
    notify: bool = True,
) -> list[AlertEvent]:
    """跑一轮评估：返回本轮新建的事件。任何单规则失败不影响其它规则。"""
    now = now or datetime.now(UTC)
    created: list[AlertEvent] = []
    async with sm() as session:
        rules = (
            (await session.execute(select(AlertRule).where(AlertRule.enabled.is_(True)).order_by(AlertRule.created_at)))
            .scalars()
            .all()
        )
        if not rules:
            return created

        # 一轮里每条规则用同一份 now：时间基准一致，排查时好对账
        for rule in rules:
            try:
                event = await _evaluate_rule(session, rule, now=now)
                if event is not None:
                    await session.commit()
                    created.append(event)
                    if notify and rule.notify:
                        await _notify(event)
            except Exception:
                # 单规则坏了（比如字段类型不对）不该拖垮整个引擎
                await session.rollback()
                log.exception("告警规则评估失败 rule=%s metric=%s", rule.name, rule.metric)
    return created


async def _evaluate_rule(session: AsyncSession, rule: AlertRule, *, now: datetime) -> AlertEvent | None:
    # 同一规则已有未关闭事件：说明问题还没处理完，别刷屏
    open_event = (
        await session.execute(
            select(AlertEvent)
            .where(AlertEvent.rule_id == rule.id, AlertEvent.state.in_(_ACTIVE_STATES))
            .order_by(AlertEvent.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if open_event is not None:
        return None

    filters = {
        "vendor": rule.filter_vendor,
        "model": rule.filter_model,
        "agent": rule.filter_agent,
        "app": rule.filter_app,
    }
    snap = await window_metrics.window_snapshot(
        session, window_s=rule.window_s, filters={k: v for k, v in filters.items() if v}, now=now
    )

    if snap["calls"] < rule.min_calls:
        return None  # 样本不足不评估：一次网络抖动不该变成告警

    value = metric_value(snap, rule.metric)
    if value < rule.threshold:
        return None

    event = AlertEvent(
        id=uuid.uuid4().hex,
        rule_id=rule.id,
        rule_name=rule.name,
        metric=rule.metric,
        threshold=rule.threshold,
        value=value,
        sample_calls=snap["calls"],
        window_s=rule.window_s,
        state="open",
        trace_id=snap["last_error_trace"],
        detail={
            "filters": {k: v for k, v in filters.items() if v},
            "top_errors": snap["top_errors"],
            "p50_ms": snap["p50_ms"],
            "p95_ms": snap["p95_ms"],
            "error_rate": snap["error_rate"],
            "cost": snap["cost"],
            "since": (now.timestamp() - rule.window_s),
        },
    )
    session.add(event)
    await session.flush()
    log.warning(
        "告警触发 rule=%s metric=%s value=%.4f threshold=%.4f calls=%d trace=%s",
        rule.name,
        rule.metric,
        value,
        rule.threshold,
        snap["calls"],
        snap["last_error_trace"] or "-",
    )
    return event


async def _notify(event: AlertEvent) -> None:
    from eap.dingtalk.webhook import send_markdown

    label = window_metrics.METRIC_LABELS.get(event.metric, event.metric)
    trace_line = f"\n> 最近失败链路：{event.trace_id}" if event.trace_id else ""
    errors = event.detail.get("top_errors") or []
    err_text = "、".join(f"{e['code']}×{e['count']}" for e in errors[:3]) if errors else "无错误明细"
    text = (
        f"### 平台告警：{event.rule_name}\n\n"
        f"- 指标：{label} = **{event.value}**（阈值 {event.threshold}）\n"
        f"- 窗口：{event.window_s} 秒，{event.sample_calls} 次调用\n"
        f"- 错误：{err_text}{trace_line}\n\n"
        f"请到 平台 → 监控 → 告警事件 认领（ack）并处理；"
        f"链路页可用 trace `{event.trace_id or '(无)'}` 定位。"
    )
    try:
        await send_markdown(f"平台告警：{event.rule_name}", text)
    except Exception:
        log.exception("告警推送失败 event=%s（事件已落库）", event.id)


def start_loop(sm: async_sessionmaker[AsyncSession], *, interval_s: float | None = None) -> asyncio.Task[None]:
    """启动周期评估任务。返回 Task 供 lifespan 退出时取消。"""

    async def _loop() -> None:
        interval = interval_s if interval_s is not None else get_settings().alert.interval_s
        log.info("告警引擎启动：每 %.0f 秒评估一轮", interval)
        while True:
            try:
                await evaluate_once(sm)
            except Exception:
                # 引擎本身挂了也不能拖死网关：记日志，下一轮再来
                log.exception("告警评估轮次失败（下轮重试）")
            await asyncio.sleep(interval)

    return asyncio.create_task(_loop(), name="alert-evaluator")
