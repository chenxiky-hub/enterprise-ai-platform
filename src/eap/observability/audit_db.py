"""审计落库。

此前 `emit_audit()` 只打日志、写 span，`audit_logs` 表一行都没有——
评审时说"有审计"是站不住的。

**关键设计：审计用独立事务提交。**
踩过的坑：把审计写进业务 session，业务随后 raise（比如"写操作被拦截"），
整笔事务回滚，审计记录跟着消失——最该留痕的拒绝事件反而丢了。
所以这里单独开 session 并 commit，无论业务成败都留痕。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.db.models import AuditLog

log = logging.getLogger(__name__)


async def record(
    sm: async_sessionmaker[AsyncSession],
    *,
    kind: str,
    actor: str,
    subject: str,
    outcome: str,
    detail: dict[str, Any] | None = None,
    trace_id: str = "",
    run_id: str = "",
    agent: str = "mcp-gateway",
) -> None:
    """独立事务写审计。

    写失败不能让主流程失败（上游抖动不该连带业务不可用），
    但必须 ERROR 日志 + 计数，便于告警。
    """
    try:
        async with sm() as session:
            session.add(
                AuditLog(
                    kind=kind,
                    actor=actor,
                    subject=subject[:128],
                    outcome=outcome,
                    detail=detail or {},
                    trace_id=trace_id,
                    run_id=run_id,
                    agent=agent,
                )
            )
            await session.commit()
    except Exception:
        log.exception("审计写入失败（不影响主流程）kind=%s subject=%s", kind, subject)


class DbAuditSink:
    """把 emit_audit 的事件落到 audit_logs。

    没有这个 sink，`emit_audit()` 只写日志和 span —— 表现就是
    "日志里明明有 chat.turn，表里一行都没有"，链路追踪也就断了应用层锚点。
    """

    def __init__(self, sm: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sm

    async def write(self, event: Any) -> None:
        detail = event.detail if isinstance(getattr(event, "detail", None), dict) else {}
        await record(
            self._sm,
            kind=event.kind,
            actor=event.actor,
            subject=event.subject,
            outcome=event.outcome,
            detail=detail,
            trace_id=getattr(event, "trace_id", "") or "",
            run_id=getattr(event, "run_id", "") or "",
            agent=getattr(event, "agent", "") or "platform-gateway",
        )
