"""回答反馈与效果度量：把"好不好用"变成能看的数据。

三个设计取舍（改之前先读）：

1. **一条消息一个人只有一票，重复提交是"改票"**
   唯一键 (message_id, user_id)。否则同一人连点五次差评，差评率就失真了。

2. **差评必须给原因，赞不需要**
   差评原因是唯一能指导改进的信号（"答非所问"和"太长"的修法完全不同）。
   没有原因的差评只能统计比例，不能指导动作。

3. **重问率是"用户没说但用脚投票"的信号**
   定义：同一用户、同一会话，在助手回答后 5 分钟内又问了一句**
   与上一句问题内容高度重叠（bigram Jaccard ≥ 0.5）**的话。
   它比"点赞/踩"真实——多数人不会去点按钮，但会直接重问一遍。

配套的还有检索质量接口（/v1/admin/kb/quality）：
命中率、弱命中率、零命中率、延迟分位、最常查不到的 10 个问题。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.base import get_session
from eap.db.models import Feedback, KbQuery, Message, User
from eap.db.models import Session as ChatSession
from eap.errors import Forbidden, InvalidRequest, NotFound
from eap.observability.tracing import current_trace_id
from eap.security import Identity, get_identity
from eap.security.rbac import require_permission

router = APIRouter(prefix="/v1", tags=["feedback"])

# 差评原因：枚举而不是自由文本 —— 自由文本无法统计，枚举才能回答"哪类问题最差"。
REASONS = {
    "inaccurate": "答案不对",
    "incomplete": "答案不全",
    "not_answer": "答非所问",
    "too_long": "太长太绕",
    "outdated": "信息过时",
    "other": "其它",
}

REASK_WINDOW_S = 300.0  # 5 分钟
REASK_SIMILARITY = 0.35  # 两句问题内容 bigram 的 Jaccard 重合度
# 为什么是 0.35 而不是 0.5：实测同话题换措辞（"备份多久一次" vs "备份几次"）
# 的 Jaccard 只有 0.33——阈值定 0.5 会把大部分真实重问漏掉，指标因此长期偏低。


class VoteIn(BaseModel):
    # 二选一：message_id（历史消息）或 trace_id（刚生成的实时回答）。
    # 为什么允许 trace_id：SSE 完成事件里没有消息主键，但界面上有链路 ID，
    # 用户能看见什么就该能用什么评价，否则"刚答完想点个踩"永远点不了。
    message_id: int | None = Field(None, ge=1)
    trace_id: str = Field("", max_length=64)
    rating: Literal[1, -1]
    reason: str = Field("", max_length=32)
    comment: str = Field("", max_length=500)


def ensure_can_vote(chat_owner_id: str, identity: Any, *, is_superuser: bool = False) -> None:
    """只能评价自己会话里的回答。

    抽成独立函数的原因：`auth.mode=disabled`（本地/测试）会整体跳过鉴权，
    接口级测试根本走不到这条判断——只能直接测这个函数，否则等于没测。
    """
    if chat_owner_id and chat_owner_id != identity.user_id and not is_superuser:
        raise Forbidden("不能评价别人的会话")


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@router.post("/feedback")
async def submit_feedback(
    body: VoteIn,
    identity: Identity = Depends(get_identity),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if body.rating == -1:
        if body.reason not in REASONS:
            raise InvalidRequest(f"差评必须给原因，可选：{'/'.join(REASONS)}")

    if body.message_id is None and not body.trace_id:
        raise InvalidRequest("需要 message_id 或 trace_id 之一")

    msg = None
    if body.message_id is not None:
        msg = await session.get(Message, body.message_id)
    elif body.trace_id:
        msg = (
            await session.execute(
                select(Message)
                .where(Message.trace_id == body.trace_id, Message.role == "assistant")
                .order_by(Message.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    if msg is None:
        raise NotFound("消息不存在")
    if msg.role != "assistant":
        raise InvalidRequest("只能评价助手的回答")

    # 只能评自己会话里的回答（管理员可复核，但不代表可以代投票）
    if msg.session_id:
        chat = await session.get(ChatSession, msg.session_id)
        if chat is not None:
            me = await session.get(User, identity.user_id)
            ensure_can_vote(chat.user_id, identity, is_superuser=bool(me and me.is_superuser))

    existing = (
        await session.execute(
            select(Feedback).where(Feedback.message_id == msg.id, Feedback.user_id == identity.user_id)
        )
    ).scalar_one_or_none()

    trace = current_trace_id()
    if existing is None:
        session.add(
            Feedback(
                id=f"fb_{uuid.uuid4().hex[:16]}",
                message_id=msg.id,
                session_id=msg.session_id or "",
                user_id=identity.user_id,
                rating=body.rating,
                reason=body.reason,
                comment=body.comment,
                trace_id=trace,
            )
        )
        action = "created"
    else:
        # 改票：覆盖最近一次投票，不追加行（否则同一条消息会堆多票）
        existing.rating = body.rating
        existing.reason = body.reason
        existing.comment = body.comment
        existing.trace_id = trace
        existing.updated_at = datetime.now(UTC)
        action = "updated"
    await session.commit()
    return {"ok": True, "action": action, "message_id": msg.id, "rating": body.rating}


@router.get("/feedback/mine")
async def my_votes(
    message_ids: str = Query("", description="逗号分隔的消息 id，用于回显当前投票状态"),
    identity: Identity = Depends(get_identity),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ids = [int(x) for x in message_ids.split(",") if x.strip().isdigit()][:200]
    if not ids:
        return {"items": []}
    rows = (
        (
            await session.execute(
                select(Feedback).where(Feedback.user_id == identity.user_id, Feedback.message_id.in_(ids))
            )
        )
        .scalars()
        .all()
    )
    return {"items": [{"message_id": r.message_id, "rating": r.rating, "reason": r.reason} for r in rows]}


@router.get("/feedback/reasons")
async def reason_options() -> dict[str, Any]:
    """前端渲染差评原因用：枚举只在前端硬编码一份，早晚会与后端不一致。"""
    return {"items": [{"key": k, "label": v} for k, v in REASONS.items()]}


async def _reask_stats(session: AsyncSession, since: datetime) -> dict[str, Any]:
    """重问率：用户没说"不好"，但又问了一遍。"""
    from eap.kb.service import content_bigrams  # 复用同一套中文切词

    rows = (
        await session.execute(
            select(Message.session_id, Message.role, Message.content, Message.created_at)
            .where(Message.created_at >= since, Message.role.in_(("user", "assistant")))
            .order_by(Message.session_id, Message.id)
        )
    ).all()

    by_session: dict[str, list[Any]] = {}
    for sid, role, content, created in rows:
        if not sid:
            continue
        by_session.setdefault(sid, []).append((role, content or "", created))

    eligible = 0  # 有机会重问的次数 = 助手回答后有下一句用户问话
    reasks = 0
    for msgs in by_session.values():
        last_user: str | None = None
        last_reply_at: datetime | None = None
        for role, content, created in msgs:
            if role == "assistant":
                last_reply_at = created
                continue
            if last_user is not None and last_reply_at is not None:
                gap = (created - last_reply_at).total_seconds()
                if 0 <= gap <= REASK_WINDOW_S:
                    eligible += 1
                    if _jaccard(content_bigrams(last_user), content_bigrams(content)) >= REASK_SIMILARITY:
                        reasks += 1
            last_user = content
            last_reply_at = None
    return {
        "eligible": eligible,
        "reasks": reasks,
        "reask_rate": round(reasks / eligible, 4) if eligible else 0.0,
        "window_s": int(REASK_WINDOW_S),
        "similarity": REASK_SIMILARITY,
    }


@router.get("/admin/feedback/stats")
async def feedback_stats(
    days: int = Query(30, ge=1, le=365),
    identity: Identity = Depends(require_permission("admin:usage:read")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=days)

    rows = (await session.execute(select(Feedback).where(Feedback.created_at >= since))).scalars().all()
    up = sum(1 for r in rows if r.rating == 1)
    down = sum(1 for r in rows if r.rating == -1)
    total = len(rows)

    reasons: dict[str, int] = {}
    for r in rows:
        if r.rating == -1:
            reasons[r.reason or "other"] = reasons.get(r.reason or "other", 0) + 1

    # 按天趋势（只给有数据的天，缺的由前端补零，避免后端造空点）
    daily: dict[str, dict[str, int]] = {}
    for r in rows:
        d = r.created_at.strftime("%Y-%m-%d")
        slot = daily.setdefault(d, {"up": 0, "down": 0})
        slot["up" if r.rating == 1 else "down"] += 1

    # 有多少回答被评价过 —— 采纳率的分母应该是"被评价的"，不是"全部回答"
    answered = (
        await session.execute(
            select(func.count()).select_from(Message).where(Message.role == "assistant", Message.created_at >= since)
        )
    ).scalar() or 0

    return {
        "days": days,
        "votes": total,
        "up": up,
        "down": down,
        "adoption_rate": round(up / total, 4) if total else None,
        "coverage": round(total / answered, 4) if answered else None,
        "answered": int(answered),
        "reasons": [
            {"key": k, "label": REASONS.get(k, k), "count": v} for k, v in sorted(reasons.items(), key=lambda x: -x[1])
        ],
        "daily": [{"date": d, **v} for d, v in sorted(daily.items())],
        "reask": await _reask_stats(session, since),
    }


@router.get("/admin/kb/quality")
async def kb_quality(
    days: int = Query(30, ge=1, le=365),
    identity: Identity = Depends(require_permission("admin:usage:read")),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """检索质量：命中 / 弱命中 / 零命中 / 延迟分位 + 最常查不到的问题。

    为什么弱命中要单列：它看起来"命中了"，实际答不上（TD-025）。
    混进命中率里，数字永远好看，问题永远不暴露。
    """
    since = datetime.now(UTC) - timedelta(days=days)
    rows = (
        (
            await session.execute(
                select(KbQuery).where(KbQuery.created_at >= since).order_by(KbQuery.created_at.desc()).limit(5000)
            )
        )
        .scalars()
        .all()
    )

    total = len(rows)
    zero = [r for r in rows if (r.hits or 0) == 0]
    weak = [r for r in rows if (r.hits or 0) > 0 and (r.weak_hits or 0) >= (r.hits or 0)]
    strong = [r for r in rows if (r.hits or 0) > 0 and (r.weak_hits or 0) < (r.hits or 0)]
    lat = sorted(r.latency_ms or 0 for r in rows)

    def q(p: float) -> int:
        return lat[min(len(lat) - 1, int(len(lat) * p))] if lat else 0

    def top_queries(items: list[KbQuery]) -> list[dict[str, Any]]:
        counter: dict[str, int] = {}
        for r in items:
            counter[r.query[:80]] = counter.get(r.query[:80], 0) + 1
        return [{"query": k, "count": v} for k, v in sorted(counter.items(), key=lambda x: -x[1])[:10]]

    return {
        "days": days,
        "total": total,
        "strong": len(strong),
        "weak": len(weak),
        "zero": len(zero),
        "strong_rate": round(len(strong) / total, 4) if total else None,
        "weak_rate": round(len(weak) / total, 4) if total else None,
        "zero_rate": round(len(zero) / total, 4) if total else None,
        "latency_p50_ms": q(0.5),
        "latency_p95_ms": q(0.95),
        "top_zero": top_queries(zero),
        "top_weak": top_queries(weak),
    }
