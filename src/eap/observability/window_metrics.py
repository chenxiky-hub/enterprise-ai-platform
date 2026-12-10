"""窗口指标计算：QPS / P95 / 错误率 / 单位成本。

为什么共用这一份实现：
    监控页和告警引擎要用**同一个口径**算指标。各写一份，
    页面显示 2% 错误率、告警说 5%，用户第一个反应是"哪个是真的"——
    两份实现总有一天会对不上。Prometheus 计数器（metrics.py）是另一层：
    面向进程指标；这里面向业务调用指标（按 应用/Agent/模型 归因）。

数据源是 ``cx_eap_llm_usage``（事实表，一次模型调用一行）：
    它已经带 trace_id / agent / app_id / 模型 / token / 金额 / latency / status，
    不需要再造一张事件表。工具调用的错误在 RunStep，属另一层，不混进来。

窗口拉取采用"取全量行、Python 聚合"而不是 SQL 分位函数：
    MySQL 8 没有 PERCENTILE_CONT，跨库（测试用 SQLite）写法也不同；
    单机中小企业规模下窗口内行数有限（SQL 层限 20000 行兜底），
    内存聚合足够快，还能顺便拿到 top_errors 和最后一条失败 trace_id。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import LlmUsage

MAX_ROWS = 20000  # 兜底：异常大的窗口不至于拖垮内存；超出时误差会标注
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)  # created_at 为空的行排最后（防御，正常不会出现）

# 告警/页面共用的指标口径
METRICS = ("error_rate", "p95_ms", "calls_per_min", "cost_per_call")
METRIC_LABELS = {
    "error_rate": "错误率",
    "p95_ms": "P95 延迟",
    "calls_per_min": "每分钟调用",
    "cost_per_call": "单次成本",
}

# 分组维度：映射到 LlmUsage 列
DIMS = ("app", "agent", "model", "vendor", "source", "entry", "error_class", "agent_version")
_DIM_COL = {
    "app": LlmUsage.app_id,
    "agent": LlmUsage.agent,
    "model": LlmUsage.model_id,
    "vendor": LlmUsage.vendor,
    "source": LlmUsage.source,
    "entry": LlmUsage.entry,
    "error_class": LlmUsage.error_class,
    "agent_version": LlmUsage.agent_version,
}


def pct(values: list[int], q: float) -> int:
    """分位：最近秩法。数据少时不会因插值给出"不存在的延迟"。"""
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[idx]


def _where_clauses(since: datetime, filters: dict[str, str]) -> list[Any]:
    conds: list[Any] = [LlmUsage.created_at >= since]
    if filters.get("vendor"):
        conds.append(LlmUsage.vendor == filters["vendor"])
    if filters.get("model"):
        conds.append(LlmUsage.model_id == filters["model"])
    if filters.get("agent"):
        conds.append(LlmUsage.agent == filters["agent"])
    if filters.get("app"):
        conds.append(LlmUsage.app_id == filters["app"])
    return conds


async def _fetch_window(
    session: AsyncSession, *, window_s: int, filters: dict[str, str], now: datetime
) -> list[LlmUsage]:
    since = now - timedelta(seconds=window_s)
    stmt = select(LlmUsage).where(*_where_clauses(since, filters)).order_by(LlmUsage.created_at.desc()).limit(MAX_ROWS)
    return list((await session.execute(stmt)).scalars().all())


def aggregate(rows: list[LlmUsage], *, window_s: int) -> dict[str, Any]:
    """把窗口内的行聚合成一份指标快照（页面与告警共用的口径）。"""
    calls = len(rows)
    errors = [r for r in rows if r.status == "error"]
    latencies = [int(r.latency_ms) for r in rows if r.latency_ms > 0]
    cost = sum(float(r.cost or 0.0) for r in rows)
    ok_calls = calls - len(errors)

    err_counts: dict[str, int] = {}
    for r in errors:
        # 首因分类优先：upstream_5xx/timeout 这类聚类维度才能聚出"Top 5 问题"；
        # 没有 error_class 的历史行退回 error_code
        code = (r.error_class or r.error_code or r.model_name or "unknown").strip()[:64]
        err_counts[code] = err_counts.get(code, 0) + 1
    # "最近失败"按发生时间取，而不是行序：SQL 排序对同秒数据不稳定
    errors_by_time = sorted(errors, key=lambda r: r.created_at or _EPOCH, reverse=True)
    last_error_trace = next((r.trace_id for r in errors_by_time if r.trace_id), "")

    return {
        "calls": calls,
        "errors": len(errors),
        "error_rate": round(len(errors) / calls, 4) if calls else 0.0,
        "calls_per_min": round(calls / window_s * 60, 2) if window_s > 0 else 0.0,
        "p50_ms": pct(latencies, 0.5),
        "p95_ms": pct(latencies, 0.95),
        "tokens": int(sum(int(r.total_tokens or 0) for r in rows)),
        "cost": round(cost, 6),
        # 单位成本按"成功调用"算：失败调用也花钱，摊进成功成本会失真放大
        "cost_per_call": round(cost / ok_calls, 6) if ok_calls else 0.0,
        "estimated": bool(any(r.estimated for r in rows)),
        "top_errors": [{"code": c, "count": n} for c, n in sorted(err_counts.items(), key=lambda kv: -kv[1])[:5]],
        "last_error_trace": last_error_trace,
        "truncated": calls >= MAX_ROWS,
    }


async def window_snapshot(
    session: AsyncSession,
    *,
    window_s: int,
    filters: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """单个窗口的总口径（告警引擎逐规则调用）。"""
    now = now or datetime.now(UTC)
    rows = await _fetch_window(session, window_s=window_s, filters=filters or {}, now=now)
    snap = aggregate(rows, window_s=window_s)
    snap["window_s"] = window_s
    snap["filters"] = filters or {}
    return snap


async def grouped_snapshot(
    session: AsyncSession,
    *,
    window_s: int,
    dims: list[str],
    now: datetime | None = None,
) -> dict[str, Any]:
    """按维度分组聚合（监控页用）。dims 取值见 DIMS。"""
    now = now or datetime.now(UTC)
    dims = [d for d in dims if d in DIMS] or ["model"]
    rows = await _fetch_window(session, window_s=window_s, filters={}, now=now)

    buckets: dict[tuple[str, ...], list[LlmUsage]] = {}
    for r in rows:
        key = tuple(_dim_value(d, r) for d in dims)
        buckets.setdefault(key, []).append(r)

    groups = [
        {**{d: v for d, v in zip(dims, key, strict=False)}, **aggregate(rs, window_s=window_s)}
        for key, rs in buckets.items()
    ]
    groups.sort(key=lambda g: -g["calls"])
    return {
        "window_s": window_s,
        "dims": dims,
        "since": (now - timedelta(seconds=window_s)).isoformat(),
        "truncated": len(rows) >= MAX_ROWS,
        "totals": aggregate(rows, window_s=window_s),
        "groups": groups[:200],
    }


def _dim_value(dim: str, r: LlmUsage) -> str:
    v = {
        "app": r.app_id,
        "agent": r.agent,
        "model": r.model_id,
        "vendor": r.vendor,
        "source": r.source,
        "entry": r.entry,
        "error_class": r.error_class,
        "agent_version": f"v{r.agent_version}" if r.agent_version else "",
    }.get(dim, "")
    return (str(v) or "").strip() or "(未归因)"
