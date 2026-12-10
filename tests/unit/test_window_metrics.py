"""窗口指标口径的正确性：监控页和告警引擎共用这一份实现，算错就是双重事故。"""

from __future__ import annotations

from datetime import UTC, datetime

from eap.db.models import LlmUsage
from eap.observability.window_metrics import aggregate, pct

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)


def _row(
    *,
    status: str = "ok",
    latency: int = 100,
    cost: float = 0.0,
    tokens: int = 100,
    trace: str = "",
    error_code: str = "",
    error_class: str = "",
) -> LlmUsage:
    return LlmUsage(
        trace_id=trace,
        status=status,
        latency_ms=latency,
        cost=cost,
        total_tokens=tokens,
        error_code=error_code,
        error_class=error_class,
        model_name="deepseek-chat",
        created_at=NOW,
    )


def test_pct_never_interpolates() -> None:
    assert pct([], 0.95) == 0
    assert pct([100], 0.95) == 100
    # 20 个值取 p95：最近秩法落在第 19 个（索引 18），不做插值
    assert pct(list(range(1, 21)), 0.95) == 19


def test_aggregate_all_ok() -> None:
    rows = [_row(latency=100 + i) for i in range(10)]
    snap = aggregate(rows, window_s=300)
    assert snap["calls"] == 10
    assert snap["errors"] == 0
    assert snap["error_rate"] == 0.0
    assert snap["p95_ms"] == 109  # 最近秩
    assert snap["calls_per_min"] == 2.0
    assert snap["cost_per_call"] == 0.0


def test_aggregate_error_rate_and_unit_cost() -> None:
    rows = [_row(latency=100) for _ in range(8)] + [
        _row(status="error", latency=50, cost=0.01, trace="tr_err1", error_code="upstream_5xx"),
        _row(status="error", latency=60, cost=0.02, trace="tr_err2", error_code="upstream_5xx"),
    ]
    snap = aggregate(rows, window_s=300)
    assert snap["calls"] == 10
    assert snap["error_rate"] == 0.2
    # 单位成本 = 窗口总成本 / 成功调用数：0.03 元 / 8 次成功
    # 失败调用也花钱，所以分子包含它——分母才是"成功次数"
    assert snap["cost_per_call"] == 0.00375
    assert snap["last_error_trace"] == "tr_err1"  # 最新失败在前（rows 顺序无关，按列表序取第一个）
    assert {"code": "upstream_5xx", "count": 2} in snap["top_errors"]


def test_aggregate_empty_window() -> None:
    snap = aggregate([], window_s=300)
    assert snap["calls"] == 0
    assert snap["error_rate"] == 0.0
    assert snap["p95_ms"] == 0
    assert snap["last_error_trace"] == ""


def test_top_errors_prefer_error_class() -> None:
    """有首因分类时聚类用它：Top 问题按"类"聚合，而不是散落的错误码。"""
    rows = [
        _row(status="error", latency=50, trace="tr1", error_code="HTTP_502_A", error_class="upstream_5xx"),
        _row(status="error", latency=50, trace="tr2", error_code="HTTP_502_B", error_class="upstream_5xx"),
        _row(status="error", latency=50, trace="tr3", error_code="UPSTREAM_TIMEOUT", error_class="upstream_timeout"),
        _row(latency=100),
    ]
    snap = aggregate(rows, window_s=300)
    top = snap["top_errors"]
    assert top[0] == {"code": "upstream_5xx", "count": 2}


def _mk_row(**kw) -> LlmUsage:
    base = dict(model_name="deepseek-chat", created_at=NOW, latency_ms=100)
    base.update(kw)
    return LlmUsage(**base)


async def test_group_by_agent_version(tmp_path) -> None:
    """新维度可以进 group_by：版本对比的查询基础；未归因行有明确标签。"""
    from eap.db import build_engine, build_sessionmaker
    from eap.observability.window_metrics import grouped_snapshot
    from tests.conftest import make_settings

    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'wm.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        from eap.db import Base

        await conn.run_sync(Base.metadata.create_all)
    sm = build_sessionmaker(engine)
    rows = [
        _mk_row(agent="采购助手", agent_version=2, model_id="m1"),
        _mk_row(agent="采购助手", agent_version=2, model_id="m1"),
        _mk_row(agent="采购助手", agent_version=3, model_id="m1"),
        _mk_row(agent="采购助手", model_id="m1"),
    ]
    async with sm() as session:
        session.add_all(rows)
        await session.commit()
        out = await grouped_snapshot(session, window_s=3600, dims=["agent_version"], now=NOW)
    await engine.dispose()
    assert {g["agent_version"] for g in out["groups"]} == {"v2", "v3", "(未归因)"}
    v2 = next(g for g in out["groups"] if g["agent_version"] == "v2")
    assert v2["calls"] == 2
