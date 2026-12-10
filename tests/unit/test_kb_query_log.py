"""检索日志与统计：没有它，优化只能靠猜。

这组测试钉住三件事：
  ① 每次检索都落一条日志（含零命中）
  ② 零命中能被统计出来（该补文档的信号）
  ③ 日志写入失败绝不能影响检索结果
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from eap.db.models import Base, KbBase, KbQuery
from eap.kb import service as kb

SAMPLE = """# 制度

## 退货时限
供应商应在收到通知后 7 日内完成确认。
"""


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        yield s
    await engine.dispose()


@pytest.mark.asyncio
async def test_search_logs_hit_and_miss(session):
    base = KbBase(id="kb_log", name="日志库", retrieval_mode="fulltext", chunk_size=300, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)

    await kb.search(session, query="退货时限", base_ids=[base.id], top_k=3, user_id="u1")
    await kb.search(session, query="完全不相干的词汇组合", base_ids=[base.id], top_k=3, user_id="u1")

    rows = (await session.execute(select(KbQuery).order_by(KbQuery.created_at))).scalars().all()
    assert len(rows) == 2, "每次检索都要落日志"
    assert rows[0].hits >= 1 and rows[0].user_id == "u1"
    assert rows[1].hits == 0, "零命中要如实记录（这是补文档的信号）"
    assert rows[0].mode in ("fulltext", "hybrid", "vector")
    assert rows[0].latency_ms >= 0


@pytest.mark.asyncio
async def test_empty_query_is_logged_too(session):
    await kb.search(session, query="   ", base_ids=["kb_x"], top_k=3)
    rows = (await session.execute(select(KbQuery))).scalars().all()
    assert len(rows) == 1 and rows[0].degraded, "空查询也要留痕，便于发现前端/调用方问题"


@pytest.mark.asyncio
async def test_logging_failure_does_not_break_search(session, monkeypatch):
    base = KbBase(id="kb_log2", name="日志库2", retrieval_mode="fulltext", chunk_size=300, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)

    async def boom(*_a, **_kw):
        raise RuntimeError("日志表挂了")

    monkeypatch.setattr(kb, "_log_query", boom)
    hits = await kb.search(session, query="退货时限", base_ids=[base.id], top_k=3)
    assert hits, "日志写失败也必须返回检索结果（否则一个小故障就变成功能不可用）"
