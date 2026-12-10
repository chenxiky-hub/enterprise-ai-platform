"""M1 验收：任取一条调用，能答出六问（谁/哪个应用/哪个版本/多久/多少钱/成没成）。

HLD 不变量 1 的直接兑现——这三问靠 agent_version / error_class 两个新维度补齐。
"""

from __future__ import annotations

import pytest

from eap.db import Base, build_engine, build_sessionmaker
from eap.db.models import LlmUsage
from eap.observability.usage import record_usage


@pytest.fixture()
async def sm(tmp_path):
    from tests.conftest import make_settings

    s = make_settings(db={"url": f"sqlite+aiosqlite:///{tmp_path / 'usage.db'}"})
    engine = build_engine(s)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield build_sessionmaker(engine)
    await engine.dispose()


async def test_six_questions_answerable(sm) -> None:
    """一次 Agent 调用落库后，六问全部有答案。"""
    ok = await record_usage(
        sm,
        user_id="u_1",
        source="platform_chat",
        entry="task",
        model_id="deepseek-chat",
        vendor="deepseek",
        model_name="deepseek-chat",
        prompt_tokens=100,
        completion_tokens=50,
        latency_ms=800,
        trace_id="tr_six",
        session_id="s_1",
        run_id="r_1",
        app_id="app_purchase",
        agent="采购助手",
        agent_version=3,
        strict=True,
    )
    assert ok
    # 失败轮：error_code 自动聚成首因
    await record_usage(
        sm,
        user_id="u_1",
        source="platform_chat",
        entry="task",
        model_id="deepseek-chat",
        vendor="deepseek",
        model_name="deepseek-chat",
        latency_ms=200,
        trace_id="tr_six_err",
        agent="采购助手",
        agent_version=3,
        status="error",
        error_code="UPSTREAM_TIMEOUT",
        strict=True,
    )

    async with sm() as session:
        from sqlalchemy import select

        good = (await session.execute(select(LlmUsage).where(LlmUsage.trace_id == "tr_six"))).scalar_one()
        bad = (await session.execute(select(LlmUsage).where(LlmUsage.trace_id == "tr_six_err"))).scalar_one()

    # 六问（成功调用）
    assert good.user_id == "u_1"  # 谁
    assert good.app_id == "app_purchase"  # 哪个应用
    assert good.agent == "采购助手" and good.agent_version == 3  # 哪个版本
    assert good.latency_ms == 800  # 多久
    assert good.cost >= 0.0 and good.status == "ok"  # 多少钱 / 成没成
    assert good.error_class == ""  # 成功行不带错误标签
    # 失败调用：首因自动聚类
    assert bad.error_class == "upstream_timeout"
    assert bad.agent_version == 3
