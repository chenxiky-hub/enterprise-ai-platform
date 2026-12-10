"""Agent 观测：按 Agent 聚合执行与花费。

为什么单独一层（而不是复用链路页）：
    链路回答"这一次请求发生了什么"，观测回答"这个 Agent 近一周表现如何"。
    两者的聚合维度不同：前者按 trace，后者按 agent；混在一起会变成"
    要么看不到单次细节，要么看不到趋势"。

数据来源：
    cx_eap_run_steps  执行次数 / 成功率 / 延迟 / token / 工具分布 / 错误
    cx_eap_llm_usage  成本（v0.83.0 起带 agent 列；历史行 agent 为空，不计入按 Agent 的成本）
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.base import get_session
from eap.db.models import LlmUsage, RunStep
from eap.security.rbac import Identity, require_permission

router = APIRouter(tags=["observability"])


def _pct(values: list[int], q: float) -> int:
    """分位：数据量小的时候用最近秩法，够用且不会因插值给出"不存在的延迟"。"""
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[idx]


@router.get("/v1/admin/observability/agents")
async def agent_observability(
    request: Request,
    days: int = Query(default=7, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:usage:read")),
) -> dict[str, Any]:
    """按 Agent 聚合近 N 天：执行、成功率、延迟分位、token、成本、工具分布、错误 Top。"""
    since = datetime.now(UTC) - timedelta(days=days)

    rows = (
        (
            await session.execute(
                select(RunStep).where(RunStep.created_at >= since).order_by(RunStep.created_at.desc()).limit(20000)
            )
        )
        .scalars()
        .all()
    )

    usage_rows = (
        await session.execute(
            select(
                LlmUsage.agent,
                func.count(LlmUsage.id),
                func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                func.coalesce(func.sum(LlmUsage.cost), 0.0),
            )
            .where(LlmUsage.created_at >= since, LlmUsage.agent != "")
            .group_by(LlmUsage.agent)
        )
    ).all()

    cost_by_agent = {a: {"calls": int(c), "tokens": int(t), "cost": float(money)} for a, c, t, money in usage_rows}

    buckets: dict[str, dict[str, Any]] = {}

    def bucket(name: str) -> dict[str, Any]:
        return buckets.setdefault(
            name,
            {
                "agent": name,
                "executions": 0,
                "failed": 0,
                "latencies": [],
                "tokens": 0,
                "tools": {},
                "errors": {},
                "kinds": {},
                "last_at": None,
            },
        )

    for r in rows:
        name = (r.agent or "").strip() or "(未署名)"
        b = bucket(name)
        b["executions"] += 1
        if r.status == "error" or r.status == "failed":
            b["failed"] += 1
        if r.latency_ms:
            b["latencies"].append(int(r.latency_ms))
        b["tokens"] += int(r.tokens or 0)
        b["kinds"][r.kind or "?"] = b["kinds"].get(r.kind or "?", 0) + 1
        # 历史行把工具名放在 title 里（tool_name 为空），两种都认
        tool = r.tool_name or (r.title if (r.kind or "") == "tool" else "")
        if tool:
            b["tools"][tool] = b["tools"].get(tool, 0) + 1
        if r.error:
            key = r.error.strip()[:80]
            b["errors"][key] = b["errors"].get(key, 0) + 1
        if b["last_at"] is None:
            b["last_at"] = r.created_at.isoformat() if r.created_at else None

    # 有些角色只在计量表里有记录（例如 synth：它不产生 RunStep 行）。
    # 不补进来的话，这部分花费在观测里就"凭空消失"了。
    for name in cost_by_agent:
        if name not in buckets:
            b = bucket(name)
            b["usage_only"] = True

    agents: list[dict[str, Any]] = []
    total_exec = total_failed = total_tokens = 0
    total_cost = 0.0
    all_latencies: list[int] = []

    for name, b in buckets.items():
        executions = b["executions"]
        cost = cost_by_agent.get(name, {})
        top_tools = sorted(b["tools"].items(), key=lambda kv: kv[1], reverse=True)[:5]
        top_errors = sorted(b["errors"].items(), key=lambda kv: kv[1], reverse=True)[:3]
        agents.append(
            {
                "agent": name,
                "executions": executions,
                "failed": b["failed"],
                "success_rate": round((executions - b["failed"]) / executions, 4) if executions else 0.0,
                "p50_ms": _pct(b["latencies"], 0.5),
                "p95_ms": _pct(b["latencies"], 0.95),
                # token 优先取计量表（按 Agent 汇总），没有再用步骤表的估算值
                "tokens": int(cost.get("tokens") or 0) or b["tokens"],
                "cost": round(float(cost.get("cost") or 0.0), 6),
                "cost_calls": int(cost.get("calls") or 0),
                "kinds": b["kinds"],
                "top_tools": [{"tool": t, "count": c} for t, c in top_tools],
                "top_errors": [{"error": e, "count": c} for e, c in top_errors],
                "last_at": b["last_at"],
                "usage_only": bool(b.get("usage_only")),
            }
        )
        total_exec += executions
        total_failed += b["failed"]
        total_tokens += b["tokens"]
        total_cost += float(cost.get("cost") or 0.0)
        all_latencies.extend(b["latencies"])

    agents.sort(key=lambda x: x["executions"], reverse=True)

    return {
        "window_days": days,
        "since": since.isoformat(),
        "totals": {
            "executions": total_exec,
            "failed": total_failed,
            "success_rate": round((total_exec - total_failed) / total_exec, 4) if total_exec else 0.0,
            "tokens": total_tokens,
            "cost": round(total_cost, 6),
            "p95_ms": _pct(all_latencies, 0.95),
            "agents": len(agents),
        },
        "agents": agents,
    }
