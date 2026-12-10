"""知识库：切片粒度、去重、检索口径。

这几个测试守的是"检索质量"而不是"能跑"：
  * 切片必须带标题路径（否则回答里给不出可核对出处）
  * 同一内容重复上传不得产生两份切片（否则答案引用重复、统计虚高）
  * 检索必须按可见范围过滤（知识库最容易出的问题是"搜到不该看的"）
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from eap.db.models import Base, KbBase
from eap.kb import service as kb

SAMPLE = """# 采购退货管理制度

## 1. 适用范围
本制度适用于所有采购订单的退货与换货，包括国内采购与跨境采购。

## 2. 退货时限
供应商应在收到退货通知后 7 日内完成退货确认。超过 7 日未确认的，由采购员升级至采购经理处理。

## 3. 审批流程
采购员发起 → 采购经理审批 → 财务复核 → 仓储出库。单笔金额超过 50 万元的，需总经理审批。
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


def test_split_keeps_heading_path():
    sections = kb.split_sections(SAMPLE)
    assert len(sections) == 3
    assert sections[0][0] == "采购退货管理制度 / 1. 适用范围"
    assert "7 日" in sections[1][1]


def test_chunk_respects_size_and_keeps_overlap():
    long_body = "第一句话说明适用范围。" * 60
    chunks = kb.chunk_text(long_body, size=200, overlap=50)
    assert len(chunks) > 1
    assert all(len(c) <= 260 for c in chunks), "切片不应显著超出上限"
    # 重叠：后一块的开头应能在前一块尾部找到
    assert chunks[1][:20] in chunks[0]


def test_chunk_document_sequence_is_monotonic():
    pieces = kb.chunk_document(SAMPLE, size=120, overlap=20)
    assert [p.seq for p in pieces] == list(range(len(pieces)))
    assert all(p.heading for p in pieces), "每片都要带标题路径"


@pytest.mark.asyncio
async def test_ingest_is_idempotent_by_content_hash(session):
    base = KbBase(id="kb_test", name="测试库", chunk_size=200, chunk_overlap=20)
    session.add(base)
    await session.commit()

    doc1, created1 = await kb.ingest(session, base=base, title="退货制度", content=SAMPLE)
    doc2, created2 = await kb.ingest(session, base=base, title="退货制度（重复上传）", content=SAMPLE)

    assert created1 is True
    assert created2 is False, "同内容重复上传不应重复入库"
    assert doc1.id == doc2.id
    stats = await kb.base_stats(session, base.id)
    assert stats["docs"] == 1
    assert stats["chunks"] == doc1.chunk_count


@pytest.mark.asyncio
async def test_search_returns_citation_and_ranks_heading(session):
    base = KbBase(id="kb_s", name="制度库", chunk_size=400, chunk_overlap=50)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="采购退货管理制度", content=SAMPLE)

    hits = await kb.search(session, query="退货时限", base_ids=[base.id], top_k=3)
    assert hits, "应该能检索到内容"
    top = hits[0]
    assert "退货" in top["text"] or "退货" in top["heading"]
    assert "采购退货管理制度" in kb.cite(top), "出处必须包含文档名"


@pytest.mark.asyncio
async def test_search_respects_base_scope(session):
    a = KbBase(id="kb_a", name="A 库")
    b = KbBase(id="kb_b", name="B 库")
    session.add_all([a, b])
    await session.commit()
    await kb.ingest(session, base=a, title="A 文档", content="## 条款\n退货时限为 7 日。")

    hits = await kb.search(session, query="退货时限", base_ids=["kb_b"], top_k=3)
    assert hits == [], "不在指定范围内的库不应被检索到"


def test_visibility_rules():
    org = KbBase(id="kb1", name="组织库", visibility="org", owner_user_id="u1")
    priv = KbBase(id="kb2", name="私人库", visibility="private", owner_user_id="u1")
    domained = KbBase(id="kb3", name="域库", visibility="org", data_domain="purchase")
    bases = [org, priv, domained]

    mine = kb.visible_bases(set(), bases, "u1")
    assert [b.id for b in mine] == ["kb1", "kb2"]

    others = kb.visible_bases(set(), bases, "u2")
    assert [b.id for b in others] == ["kb1"], "别人的私人库不可见；带数据域的库在未映射部门时不可见"
