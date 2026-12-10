"""写操作审批：拦下 → 生成审批单 → 批准后「用同样参数重试」才放行。

为什么不是"批准一次，这个工具以后都能用"：

    写操作的风险在**这一次动到的数据**，不在工具本身。
    "允许调 refund" 和"允许退款这张单 320 元"是两件事。
    所以审批单绑定的是「人 + 工具 + 入参指纹」，并且**只能消费一次**。

三个状态转移：

    pending  --approve-->  approved(未消费)  --执行-->  approved(consumed_at 有值)
    pending  --reject -->  rejected

匹配规则（`match_approval`）：
    同一个人 + 同一个工具 + 同一个入参指纹 + approved + 未消费
    → 说明"他申请过、也批了、还没用掉"，可以执行
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.db.models import Approval

KIND = "write_action"


def args_fingerprint(arguments: dict[str, Any] | None) -> str:
    """入参指纹。

    用 canonical JSON（键排序、无空格）再做 sha256 —— 同样的参数必须得到同样的值，
    否则"重试一次"会因为键序不同而匹配不到自己刚批的那张单。
    """
    canonical = json.dumps(arguments or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def find_actionable(
    sm: async_sessionmaker[AsyncSession],
    *,
    user_id: str,
    tool: str,
    fingerprint: str,
) -> Approval | None:
    """已批未消费的单（能直接执行的那张）。"""
    async with sm() as s:
        row = (
            await s.execute(
                select(Approval)
                .where(
                    Approval.requested_by == user_id,
                    Approval.kind == KIND,
                    Approval.target == tool,
                    Approval.args_hash == fingerprint,
                    Approval.status == "approved",
                    Approval.consumed_at.is_(None),
                )
                .order_by(Approval.decided_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return row


async def ensure_pending(
    sm: async_sessionmaker[AsyncSession],
    *,
    user_id: str,
    user_name: str,
    tool: str,
    fingerprint: str,
    arguments: dict[str, Any] | None,
    reason: str,
    trace_id: str,
) -> tuple[Approval, bool]:
    """拿到（或创建）待审批单。返回 (单子, 是否新建)。

    幂等：同人同工具同参数重复调用，不会刷出一堆重复单 ——
    否则模型每重试一次就在审批中心堆一条，审批人会被噪音淹没。
    """
    async with sm() as s:
        existing = (
            await s.execute(
                select(Approval)
                .where(
                    Approval.requested_by == user_id,
                    Approval.kind == KIND,
                    Approval.target == tool,
                    Approval.args_hash == fingerprint,
                    Approval.status == "pending",
                )
                .order_by(Approval.created_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False

        row = Approval(
            id=f"ap_{uuid.uuid4().hex[:16]}",
            kind=KIND,
            target=tool,
            payload=json.dumps(arguments or {}, ensure_ascii=False)[:2000],
            reason=reason,
            status="pending",
            requested_by=user_id,
            requested_name=user_name or user_id,
            trace_id=trace_id,
            args_hash=fingerprint,
        )
        s.add(row)
        await s.commit()
        return row, True


async def consume(
    session: AsyncSession,
    approval: Approval,
    *,
    trace_id: str,
) -> None:
    """标记这一单已被执行。**一单一次**，用完即废。

    用同一把 session（调用方的事务）：如果这次执行最终失败，
    消费标记也跟着回滚 —— 不会出现"批了、没执行成、单子却没了"。
    """
    approval.consumed_at = datetime.now(UTC)
    approval.consumed_trace = trace_id
    session.add(approval)
    await session.flush()


def describe(approval: Approval) -> str:
    """给模型和用户看的一句话。"""
    return (
        f"写操作已生成审批单 {approval.id}（工具 {approval.target}）。"
        "审批通过后，**用完全相同的参数重试**即可执行；一单只能执行一次。"
    )
