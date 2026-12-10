"""成本账单与部门预算的钉住测试。

背景（迭代 1「能算钱」）：平台计量一直有，但价目表是空的，
所有成本恒为 0——监控页的单位成本、评测的成本对比全是装饰。
这组测试钉住三件事：
  1. 账单按"主部门"归属，一人多部门不重复计费
  2. 未配价的调用必须被单独计数（否则总成本看起来像在省钱）
  3. 部门预算按金额告警，且**不拦截**调用
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.db import Base, build_engine, build_sessionmaker
from eap.db.models import Department, LlmUsage, QuotaAlert, QuotaRule, User, UserDepartment
from eap.observability.cost_bill import bill, parse_month, prev_month
from eap.quotas.service import evaluate_alerts, used_cost


@pytest.fixture()
async def db(tmp_path):
    from tests.conftest import make_settings

    settings = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'cost.db'}"})
    engine = build_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm: async_sessionmaker[AsyncSession] = build_sessionmaker(engine)

    now = datetime.now(UTC)
    async with sm() as s:
        s.add_all(
            [
                User(
                    id="u1",
                    username="zhang",
                    display_name="张三",
                    user_type="dingtalk_employee",
                    dingtalk_user_id="dt_zhang",
                ),
                User(
                    id="u2",
                    username="li",
                    display_name="李四",
                    user_type="dingtalk_employee",
                    dingtalk_user_id="dt_li",
                ),
                Department(dept_id="d1", name="采购部", parent_id="", path="总部/采购部"),
                Department(dept_id="d2", name="市场部", parent_id="", path="总部/市场部"),
                UserDepartment(user_id="u1", dept_id="d1", is_primary=True),
                # u1 同时挂在市场部（非主部门）：账单不能把他算进市场部
                UserDepartment(user_id="u1", dept_id="d2", is_primary=False),
                LlmUsage(
                    trace_id="t1",
                    user_id="u1",
                    source="platform_chat",
                    entry="web_chat",
                    agent="purchase_analyst",
                    model_id="deepseek-chat",
                    vendor="deepseek",
                    model_name="deepseek-chat",
                    prompt_tokens=600,
                    completion_tokens=400,
                    total_tokens=1000,
                    cached_tokens=300,  # 命中率 = 300/600 = 50%
                    cost=0.02,
                    price_id="mp_x",
                    created_at=now,
                ),
                LlmUsage(
                    trace_id="t2",
                    user_id="u2",
                    source="platform_chat",
                    entry="eval",
                    agent="",
                    model_id="deepseek-chat",
                    vendor="deepseek",
                    model_name="deepseek-chat",
                    prompt_tokens=300,
                    completion_tokens=200,
                    total_tokens=500,
                    cost=0.0,
                    price_id="",  # 未配价
                    created_at=now,
                ),
            ]
        )
        await s.commit()

    yield sm
    await engine.dispose()


async def test_parse_month_and_prev() -> None:
    period, start, end = parse_month("2026-11")
    assert period == "2026-11"
    assert (start.year, start.month, start.day) == (2026, 11, 1)
    assert (end.year, end.month) == (2026, 12)
    assert prev_month("2026-01") == "2025-12"
    with pytest.raises(ValueError):
        parse_month("2026-13")


async def test_bill_by_dept_uses_primary_department(db) -> None:
    async with db() as s:
        data = await bill(s, month=datetime.now(UTC).strftime("%Y-%m"), group_by="dept")

    assert data["totals"]["cost"] == pytest.approx(0.02)
    assert data["totals"]["calls"] == 2
    # 未配价的 1 笔必须被点出来
    assert data["totals"]["unpriced_calls"] == 1
    assert data["totals"]["priced_ratio"] == pytest.approx(0.5)
    # 缓存命中率：只有 t1 带 cached_tokens=300 / prompt=600 → 50%
    assert data["totals"]["cached_tokens"] == 300
    assert data["totals"]["prompt_tokens"] == 900
    assert data["totals"]["cache_hit_rate"] == pytest.approx(0.3333)

    by_label = {r["label"]: r for r in data["rows"]}
    assert by_label["采购部"]["cost"] == pytest.approx(0.02)
    assert by_label["采购部"]["users"] == 1
    assert by_label["采购部"]["cache_hit_rate"] == pytest.approx(0.5)
    # 张三还挂在市场部（非主部门）→ 市场部不应出现这笔花费
    assert "市场部" not in by_label
    assert by_label["(未归属部门)"]["unpriced_calls"] == 1


async def test_bill_by_agent_marks_unattributed(db) -> None:
    async with db() as s:
        data = await bill(s, group_by="agent")
    labels = {r["label"] for r in data["rows"]}
    assert "purchase_analyst" in labels
    assert "(未归因)" in labels


async def test_bill_includes_budget_progress(db) -> None:
    async with db() as s:
        s.add(QuotaRule(id="q1", scope="dept", scope_id="d1", period="month", cost_limit=0.01))
        await s.commit()
        data = await bill(s, group_by="dept")

    row = next(r for r in data["rows"] if r["label"] == "采购部")
    assert row["budget"] == pytest.approx(0.01)
    assert row["budget_pct"] == pytest.approx(2.0)  # 0.02 / 0.01


async def test_bill_rejects_unknown_group(db) -> None:
    async with db() as s:
        with pytest.raises(ValueError):
            await bill(s, group_by="department")


async def test_dept_budget_alert_carries_amount_and_does_not_block(db) -> None:
    async with db() as s:
        s.add(QuotaRule(id="qb", scope="dept", scope_id="d1", period="month", cost_limit=0.01, alert_pcts="[80,100]"))
        await s.commit()
        spent = await used_cost(s, scope="dept", scope_id="d1", period="month")
    assert spent == pytest.approx(0.02)

    created = await evaluate_alerts(db, user_id="u1", vendor_id="deepseek")
    kinds = {(c["kind"], c["threshold_pct"]) for c in created}
    assert kinds == {("cost", 80), ("cost", 100)}
    over = next(c for c in created if c["threshold_pct"] == 100)
    assert over["used_cost"] == pytest.approx(0.02)
    assert over["limit_cost"] == pytest.approx(0.01)

    async with db() as s:
        alerts = (await s.execute(__import__("sqlalchemy").select(QuotaAlert))).scalars().all()
        assert len(alerts) == 2
        assert {a.level for a in alerts} == {"warn", "budget"}
        # 预算告警不产生"拦截"，只记事实
        assert all(a.used_cost > 0 for a in alerts)

    # 幂等：再评估一次不会重复落库
    again = await evaluate_alerts(db, user_id="u1", vendor_id="deepseek")
    assert again == []
