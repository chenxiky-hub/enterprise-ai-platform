"""成本账单：把一个自然月花掉的钱按维度摊开。

为什么不是又一个 usage 报表：
  用量报表回答"用了多少 token"，账单要回答**"这个部门这个月该付多少钱"**。
  两者口径不同——账单只认 `llm_usage.cost`（写入时按当时单价结算的事实），
  并且必须把**未配价笔数**摆出来，否则总成本会低得离谱还看起来很正常。

归属规则（决定了账单能不能对得上）：
  * 部门：按用户**主部门**归属。一人多部门不重复计费，否则部门加总会超过总花费。
  * Agent / 入口 / 模型：直接用计量行上的归因字段（M1 已保证每次调用都带）。
  * 没有归因的记 "(未归因)"，不往某个部门身上硬摊。
"""

from __future__ import annotations

import calendar
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import Department, LlmUsage, QuotaRule, User, UserDepartment

GROUP_FIELDS = {
    "dept": "部门",
    "agent": "Agent",
    "entry": "入口",
    "model": "模型",
    "user": "用户",
}
MAX_ROWS = 50


def parse_month(month: str = "", now: datetime | None = None) -> tuple[str, datetime, datetime]:
    """把 "2026-11" 解析成 [月初, 下月初) 的 UTC 区间。空 = 当前月。"""
    now = now or datetime.now(UTC)
    if not month:
        month = f"{now.year:04d}-{now.month:02d}"
    try:
        year_s, month_s = month.split("-")
        year, mon = int(year_s), int(month_s)
        if not 1 <= mon <= 12 or not 2000 <= year <= 2100:
            raise ValueError
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"month 需形如 2026-11，收到：{month!r}") from exc
    start = datetime(year, mon, 1, tzinfo=UTC)
    if mon == 12:
        end = datetime(year + 1, 1, 1, tzinfo=UTC)
    else:
        end = datetime(year, mon + 1, 1, tzinfo=UTC)
    return f"{year:04d}-{mon:02d}", start, end


def prev_month(month: str) -> str:
    year, mon = (int(x) for x in month.split("-"))
    return f"{year - 1:04d}-12" if mon == 1 else f"{year:04d}-{mon - 1:02d}"


def _unpriced_expr():
    return func.coalesce(func.sum(case((LlmUsage.price_id == "", 1), else_=0)), 0)


def hit_rate(cached: int, prompt: int) -> float:
    """缓存命中率 = 命中输入 / 总输入。分母为 0 时按 0（没有输入就没有命中可言）。"""
    return round(cached / prompt, 4) if prompt > 0 else 0.0


async def _totals(session: AsyncSession, start: datetime, end: datetime) -> dict[str, Any]:
    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(LlmUsage.cost), 0),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                func.coalesce(func.sum(LlmUsage.cached_tokens), 0),
                func.count(),
                _unpriced_expr(),
            ).where(LlmUsage.created_at >= start, LlmUsage.created_at < end)
        )
    ).one()
    cost, tokens, cached, calls, unpriced = (
        float(row[0] or 0),
        int(row[1] or 0),
        int(row[2] or 0),
        int(row[3] or 0),
        int(row[4] or 0),
    )
    prompt = (
        await session.execute(
            select(func.coalesce(func.sum(LlmUsage.prompt_tokens), 0)).where(
                LlmUsage.created_at >= start, LlmUsage.created_at < end
            )
        )
    ).scalar_one()
    return {
        "cost": round(cost, 4),
        "tokens": tokens,
        "calls": calls,
        "unpriced_calls": unpriced,
        "priced_ratio": round((calls - unpriced) / calls, 4) if calls else 0.0,
        "cached_tokens": cached,
        "prompt_tokens": int(prompt or 0),
        "cache_hit_rate": hit_rate(cached, int(prompt or 0)),
    }


async def _by_column(session: AsyncSession, col, start: datetime, end: datetime) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(
                col,
                func.count(),
                func.coalesce(func.sum(LlmUsage.cost), 0),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                func.coalesce(func.sum(LlmUsage.cached_tokens), 0),
                func.coalesce(func.sum(LlmUsage.prompt_tokens), 0),
                _unpriced_expr(),
            )
            .where(LlmUsage.created_at >= start, LlmUsage.created_at < end)
            .group_by(col)
        )
    ).all()
    return [
        {
            "key": (k or ""),
            "calls": int(c or 0),
            "cost": round(float(cost or 0), 4),
            "tokens": int(t or 0),
            "cached_tokens": int(cd or 0),
            "prompt_tokens": int(pt or 0),
            "cache_hit_rate": hit_rate(int(cd or 0), int(pt or 0)),
            "unpriced_calls": int(u or 0),
        }
        for k, c, cost, t, cd, pt, u in rows
    ]


async def _by_dept(session: AsyncSession, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """按主部门归属。先在库里按用户聚合，再在内存里折算到部门（人数量级很小）。"""
    per_user = (
        await session.execute(
            select(
                LlmUsage.user_id,
                func.count(),
                func.coalesce(func.sum(LlmUsage.cost), 0),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                func.coalesce(func.sum(LlmUsage.cached_tokens), 0),
                func.coalesce(func.sum(LlmUsage.prompt_tokens), 0),
                _unpriced_expr(),
            )
            .where(LlmUsage.created_at >= start, LlmUsage.created_at < end)
            .group_by(LlmUsage.user_id)
        )
    ).all()

    links = (
        await session.execute(select(UserDepartment.user_id, UserDepartment.dept_id, UserDepartment.is_primary))
    ).all()
    primary: dict[str, str] = {}
    fallback: dict[str, str] = {}
    for uid, dept_id, is_primary in links:
        if is_primary:
            primary.setdefault(uid, dept_id)
        fallback.setdefault(uid, dept_id)

    # 三级归属：主部门 → 任一关联部门 → users.department 文本字段（钉钉同步写入）
    # 少了这一层，历史上"只填了部门名、没建关联"的人会整片掉进"未归属"。
    text_dept = {u.id: (u.department or "") for u in (await session.execute(select(User))).scalars().all()}

    buckets: dict[str, dict[str, Any]] = {}
    for uid, calls, cost, tokens, cached, prompt, unpriced in per_user:
        dept_id = primary.get(uid) or fallback.get(uid) or text_dept.get(uid, "") or ""
        b = buckets.setdefault(
            dept_id,
            {"calls": 0, "cost": 0.0, "tokens": 0, "cached": 0, "prompt": 0, "unpriced_calls": 0, "users": 0},
        )
        b["calls"] += int(calls or 0)
        b["cost"] += float(cost or 0)
        b["tokens"] += int(tokens or 0)
        b["cached"] += int(cached or 0)
        b["prompt"] += int(prompt or 0)
        b["unpriced_calls"] += int(unpriced or 0)
        b["users"] += 1

    names = {d.dept_id: d.name for d in (await session.execute(select(Department))).scalars().all()}
    out = []
    for dept_id, b in buckets.items():
        out.append(
            {
                "key": dept_id,
                "calls": b["calls"],
                "cost": round(b["cost"], 4),
                "tokens": b["tokens"],
                "cached_tokens": b["cached"],
                "prompt_tokens": b["prompt"],
                "cache_hit_rate": hit_rate(b["cached"], b["prompt"]),
                "unpriced_calls": b["unpriced_calls"],
                "users": b["users"],
            }
        )
    # 名称在路由层补（这里只保证 key 稳定）
    for item in out:
        # 文本部门（回退口径）的 key 本身就是名字，直接用它当标签
        item["_name"] = names.get(item["key"], "") or item["key"]
    return out


async def _daily(session: AsyncSession, start: datetime, end: datetime) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(
                func.date(LlmUsage.created_at).label("d"),
                func.coalesce(func.sum(LlmUsage.cost), 0),
                func.count(),
            )
            .where(LlmUsage.created_at >= start, LlmUsage.created_at < end)
            .group_by("d")
            .order_by("d")
        )
    ).all()
    return [{"date": str(d), "cost": round(float(c or 0), 4), "calls": int(n or 0)} for d, c, n in rows]


async def _dept_budgets(session: AsyncSession) -> dict[str, float]:
    rows = (
        await session.execute(
            select(QuotaRule.scope_id, QuotaRule.cost_limit).where(
                QuotaRule.scope == "dept", QuotaRule.enabled.is_(True), QuotaRule.period == "month"
            )
        )
    ).all()
    return {sid: float(limit or 0) for sid, limit in rows if limit and limit > 0}


async def bill(
    session: AsyncSession,
    *,
    month: str = "",
    group_by: str = "dept",
    now: datetime | None = None,
) -> dict[str, Any]:
    """出一个月的账单：合计 + 按维度分解 + 日趋势 + 上月对比。"""
    if group_by not in GROUP_FIELDS:
        raise ValueError(f"group_by 只支持 {sorted(GROUP_FIELDS)}，收到：{group_by!r}")

    period, start, end = parse_month(month, now)
    totals = await _totals(session, start, end)

    if group_by == "dept":
        raw = await _by_dept(session, start, end)
    else:
        col = {
            "agent": LlmUsage.agent,
            "entry": LlmUsage.entry,
            "model": LlmUsage.model_id,
            "user": LlmUsage.user_id,
        }[group_by]
        raw = await _by_column(session, col, start, end)

    # 标签：部门/用户要翻译成人名部门名，其余空值给明确的占位
    labels: dict[str, str] = {}
    if group_by == "dept":
        for item in raw:
            item["key"] = item["key"] or ""
            labels[item["key"]] = item.pop("_name", "") or "(未归属部门)"
    elif group_by == "user":
        names = {u.id: (u.display_name or u.username) for u in (await session.execute(select(User))).scalars().all()}
        labels = {item["key"]: names.get(item["key"], item["key"] or "(未知用户)") for item in raw}
    elif group_by == "agent":
        labels = {item["key"]: item["key"] or "(未归因)" for item in raw}
    elif group_by == "entry":
        labels = {item["key"]: item["key"] or "(未记录)" for item in raw}
    else:
        labels = {item["key"]: item["key"] or "(未记录)" for item in raw}

    budgets = await _dept_budgets(session) if group_by == "dept" else {}

    rows = []
    for item in raw:
        cost = item["cost"]
        key = item["key"]
        row = {
            **item,
            "label": labels.get(key, key),
            "share": round(cost / totals["cost"], 4) if totals["cost"] else 0.0,
        }
        limit = budgets.get(key, 0.0)
        if limit:
            row["budget"] = limit
            row["budget_pct"] = round(cost / limit, 4)
        rows.append(row)

    rows.sort(key=lambda r: (-r["cost"], -r["calls"]))
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]

    # 上月同口径对比：只有一个数字也能看出趋势，没有就不编
    prev_period = prev_month(period)
    _, p_start, p_end = parse_month(prev_period)
    prev_totals = await _totals(session, p_start, p_end)
    delta = None
    if prev_totals["cost"] > 0:
        delta = round((totals["cost"] - prev_totals["cost"]) / prev_totals["cost"], 4)

    return {
        "month": period,
        "group_by": group_by,
        "label": GROUP_FIELDS[group_by],
        "range": {"start": start.isoformat(), "end": end.isoformat()},
        "totals": totals,
        "prev_totals": prev_totals,
        "cost_delta": delta,
        "rows": rows,
        "rows_truncated": truncated,
        "daily": await _daily(session, start, end),
        "days_in_month": calendar.monthrange(int(period[:4]), int(period[5:]))[1],
    }
