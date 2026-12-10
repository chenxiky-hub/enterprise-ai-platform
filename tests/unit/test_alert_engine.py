"""告警引擎行为约束：触发、去重、样本量防误报、推送。

这些规则是"30 秒收到告警"验收标准的实现层：
  * 窗口内错误率超阈值 → 建 open 事件
  * 事件没关掉 → 不重复触发（否则告警就是噪音）
  * 样本量不足 → 不评估（一次抖动不该叫醒值班的人）
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from eap.alerts.engine import evaluate_once, metric_value
from eap.db import Base, build_engine, build_sessionmaker
from eap.db.models import AlertEvent, AlertRule, LlmUsage
from eap.observability.window_metrics import METRICS

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)


def _usage(
    *,
    status: str = "ok",
    trace: str = "",
    error_code: str = "",
    latency: int = 100,
    vendor: str = "deepseek",
    created_at: datetime | None = None,
) -> LlmUsage:
    return LlmUsage(
        trace_id=trace,
        status=status,
        latency_ms=latency,
        error_code=error_code,
        model_name="deepseek-chat",
        vendor=vendor,
        # 落在评估窗口内：评估时刻是 NOW+301s、窗口 300s，数据必须在 (NOW+1, NOW+301] 里
        created_at=created_at or (NOW + timedelta(seconds=60)),
    )


@pytest.fixture()
async def sm(tmp_path):
    from tests.conftest import make_settings

    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'alert.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield build_sessionmaker(engine)
    await engine.dispose()


async def _add_rule(sm, **kw) -> str:
    defaults = dict(
        id="rule_1",
        name="错误率过高",
        metric="error_rate",
        threshold=0.2,
        window_s=300,
        min_calls=5,
        enabled=True,
        notify=False,
    )
    defaults.update(kw)
    async with sm() as session:
        session.add(AlertRule(**defaults))
        await session.commit()
    return defaults["id"]


async def _seed_usage(sm, *, errors: int, ok: int = 10, base_offset_s: int = 50) -> None:
    """错开的时刻写入：'最近失败'必须取时间上最新的一条。

    base_offset_s 是最早一行相对 NOW 的偏移，评估时刻必须落在其后 window_s 内。
    """
    async with sm() as session:
        for i in range(ok):
            session.add(_usage(trace=f"tr_ok_{i}", created_at=NOW + timedelta(seconds=base_offset_s + i)))
        for i in range(errors):
            session.add(
                _usage(
                    status="error",
                    trace=f"tr_err_{i}",
                    error_code="upstream_5xx",
                    created_at=NOW + timedelta(seconds=base_offset_s + 10 + i),
                )
            )
        await session.commit()


def test_metric_value_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="未知指标"):
        metric_value({"calls": 1}, "bogus_metric")
    assert set(METRICS) == {"error_rate", "p95_ms", "calls_per_min", "cost_per_call"}


async def test_breach_creates_open_event(sm):
    await _add_rule(sm)
    await _seed_usage(sm, errors=3, ok=10)  # 错误率 3/13 ≈ 0.23 > 0.2
    events = await evaluate_once(sm, now=NOW + timedelta(seconds=301), notify=False)
    assert len(events) == 1
    e = events[0]
    assert e.state == "open"
    assert e.metric == "error_rate"
    assert e.sample_calls == 13
    assert e.trace_id == "tr_err_2"  # 时间上最新的失败调用，点进链路用
    assert e.detail["top_errors"][0]["code"] == "upstream_5xx"


async def test_no_breach_below_min_calls(sm):
    """样本量不足不评估：窗口内只有 3 次调用（全失败）也不告警。"""
    await _add_rule(sm, min_calls=100)
    await _seed_usage(sm, errors=3, ok=0)
    events = await evaluate_once(sm, now=NOW + timedelta(seconds=301), notify=False)
    assert events == []


async def test_open_event_dedupes(sm):
    """事件没被关掉就不再触发：告警是状态机，不是消息流。"""
    await _add_rule(sm)
    await _seed_usage(sm, errors=5, ok=5)
    first = await evaluate_once(sm, now=NOW + timedelta(seconds=301), notify=False)
    second = await evaluate_once(sm, now=NOW + timedelta(seconds=601), notify=False)
    assert len(first) == 1 and second == []
    async with sm() as session:
        count = len((await session.execute(select(AlertEvent))).scalars().all())
    assert count == 1


async def test_retrigger_after_close(sm):
    """事件关闭后规则恢复评估：问题复发要能再报。"""
    await _add_rule(sm)
    await _seed_usage(sm, errors=5, ok=5)
    (await evaluate_once(sm, now=NOW + timedelta(seconds=301), notify=False))
    async with sm() as session:
        e = (await session.execute(select(AlertEvent))).scalar_one()
        e.state = "closed"
        e.closed_at = NOW
        await session.commit()
    await _seed_usage(sm, errors=5, ok=5, base_offset_s=400)  # 新窗口里问题仍在
    again = await evaluate_once(sm, now=NOW + timedelta(seconds=601), notify=False)
    assert len(again) == 1


async def test_disabled_rule_skipped(tmp_path):
    from tests.conftest import make_settings

    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'a.db'}"})
    engine = build_engine(s)
    from eap.db import build_sessionmaker

    sm = build_sessionmaker(engine)
    try:
        async with engine.begin() as conn:
            from eap.db import Base

            await conn.run_sync(Base.metadata.create_all)
        await _add_rule(sm, enabled=False)
        await _seed_usage(sm, errors=10, ok=0)
        events = await evaluate_once(sm, now=NOW + timedelta(seconds=301), notify=False)
        assert events == []
    finally:
        await engine.dispose()


async def test_filter_excludes_other_vendor(tmp_path):
    """规则的厂商过滤：其它厂商的错误不该触发本规则。"""
    from eap.db import Base, build_sessionmaker
    from tests.conftest import make_settings

    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'b.db'}"})
    engine = build_engine(s)
    sm = build_sessionmaker(engine)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await _add_rule(sm, filter_vendor="deepseek")
        async with sm() as session:
            for _ in range(10):
                session.add(_usage(status="error", vendor="qwen", trace="tr_x", error_code="e"))
            await session.commit()
        events = await evaluate_once(sm, now=NOW + timedelta(seconds=301), notify=False)
        assert events == []
    finally:
        await engine.dispose()


async def test_invalid_request_on_unknown_metric(sm):
    from eap.alerts.engine import _evaluate_rule

    await _add_rule(sm, metric="bogus")
    await _seed_usage(sm, errors=3, ok=10)  # 先保证样本量足够，才会走到取值那一步
    async with sm() as session:
        rule = (await session.execute(select(AlertRule))).scalar_one()
        with pytest.raises(ValueError, match="未知指标"):
            await _evaluate_rule(session, rule, now=NOW)
