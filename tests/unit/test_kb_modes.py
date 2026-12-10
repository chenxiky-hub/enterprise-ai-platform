"""三种检索模式：fulltext（零 token）/ hybrid（存 MySQL）/ vector（外部向量库）。

核心要被钉住的一件事：**测试阶段不能因为入库就偷偷花 embedding 的钱。**
所以 `fulltext` 模式必须做到"一次 embedding 都不调"——这不是优化，是账。
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from eap.db.models import Base, KbBase, KbChunk, KbQuery
from eap.kb import embedding as emb
from eap.kb import service as kb
from eap.kb import vector_store as vs

SAMPLE = """# 采购制度

## 1. 退货时限
供应商应在收到退货通知后 7 日内完成退货确认。

## 2. 审批
单笔金额超过 50 万元的，需总经理审批。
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


class SpyProvider:
    """记录调用次数，用来证明"没花钱"。"""

    model = "spy-embedding"

    def __init__(self) -> None:
        self.calls = 0
        self.texts = 0

    async def embed(self, texts):
        self.calls += 1
        self.texts += len(texts)
        return [[1.0, 0.0] for _ in texts]


class FakeStore:
    def __init__(self) -> None:
        self.upserted: list[dict] = []
        self.deleted_bases: list[str] = []
        self.search_hits: list[dict] = []
        self.search_calls = 0

    async def ensure_collection(self) -> None:
        return None

    async def upsert(self, points):
        self.upserted.extend(points)

    async def delete_by_base(self, base_id):
        self.deleted_bases.append(base_id)

    async def search(self, vector, base_ids, limit=20):
        self.search_calls += 1
        return list(self.search_hits)


def _patch(monkeypatch, provider, store=None):
    async def fake_provider(_s, _st):
        return provider

    async def fake_store(_s, _st, force=False):
        return store

    monkeypatch.setattr(emb, "resolve_provider", fake_provider)
    monkeypatch.setattr(vs, "resolve_store", fake_store)
    fake_settings = type("S", (), {"embedding": type("E", (), {"weight": 0.6})()})()
    monkeypatch.setattr(kb, "get_settings", lambda: fake_settings, raising=False)


@pytest.mark.asyncio
async def test_fulltext_mode_spends_zero_tokens(session, monkeypatch):
    spy = SpyProvider()
    _patch(monkeypatch, spy, FakeStore())

    base = KbBase(id="kb_ft", name="全文库", retrieval_mode="fulltext", chunk_size=200, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)
    await kb.search(session, query="退货时限", base_ids=[base.id], top_k=3, roles=[])

    assert spy.calls == 0, "fulltext 模式必须一次 embedding 都不调（否则测试期就在烧 token）"
    rows = (await session.execute(KbChunk.__table__.select().where(KbChunk.base_id == base.id))).all()
    assert all(r.embedding is None for r in rows), "fulltext 模式不应写向量"


@pytest.mark.asyncio
async def test_hybrid_mode_embeds_into_mysql(session, monkeypatch):
    spy = SpyProvider()
    _patch(monkeypatch, spy, FakeStore())

    base = KbBase(id="kb_hy", name="混合库", retrieval_mode="hybrid", chunk_size=200, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)

    assert spy.calls >= 1, "hybrid 模式应调用 embedding"
    rows = (await session.execute(KbChunk.__table__.select().where(KbChunk.base_id == base.id))).all()
    assert any(r.embedding for r in rows), "hybrid 模式的向量应存在 MySQL"


@pytest.mark.asyncio
async def test_vector_mode_pushes_to_external_store(session, monkeypatch):
    spy = SpyProvider()
    store = FakeStore()
    _patch(monkeypatch, spy, store)

    base = KbBase(id="kb_ve", name="向量库", retrieval_mode="vector", chunk_size=200, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)

    assert store.upserted, "vector 模式应把向量写入外部向量库"
    payload = store.upserted[0]["payload"]
    assert payload["base_id"] == "kb_ve"
    rows = (await session.execute(KbChunk.__table__.select().where(KbChunk.base_id == base.id))).all()
    assert all(r.embedding is None for r in rows), "vector 模式不应在 MySQL 里冗余存向量"


@pytest.mark.asyncio
async def test_vector_search_finds_chunk_without_keyword_match(session, monkeypatch):
    """向量库命中要能进结果——即使全文一个字都没匹配上。"""
    spy = SpyProvider()
    store = FakeStore()
    _patch(monkeypatch, spy, store)

    base = KbBase(id="kb_vs", name="向量检索库", retrieval_mode="vector", chunk_size=200, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)

    row = (await session.execute(KbChunk.__table__.select().where(KbChunk.base_id == base.id))).all()[0]
    store.search_hits = [{"chunk_id": row.id, "score": 0.91}]

    hits = await kb.search(session, query="货物送错了怎么办", base_ids=[base.id], top_k=3, roles=[])
    assert hits, "向量库命中应进入结果"
    assert hits[0]["chunk_id"] == row.id
    assert store.search_calls == 1


@pytest.mark.asyncio
async def test_rebuild_switching_mode_backfills_vectors(session, monkeypatch):
    """从 fulltext 切到 hybrid 后重建，必须把向量补上（否则等于没切）。"""
    spy = SpyProvider()
    _patch(monkeypatch, spy, FakeStore())

    base = KbBase(id="kb_sw", name="切换库", retrieval_mode="fulltext", chunk_size=200, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)
    assert spy.calls == 0

    base.retrieval_mode = "hybrid"
    await session.commit()
    await kb.rebuild_base(session, base)

    rows = (await session.execute(KbChunk.__table__.select().where(KbChunk.base_id == base.id))).all()
    assert any(r.embedding for r in rows), "切模式并重建后应补上向量"
    assert spy.calls >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["embedding", "search"])
async def test_vector_failure_keeps_fulltext_and_records_degradation(session, monkeypatch, stage):
    spy = SpyProvider()
    store = FakeStore()
    _patch(monkeypatch, spy, store)
    base = KbBase(id="kb_failure", name="故障库", retrieval_mode="fulltext", chunk_size=200, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)
    base.retrieval_mode = "vector"
    await session.commit()

    async def fail(*args, **kwargs):
        raise TimeoutError("simulated outage")

    if stage == "embedding":
        monkeypatch.setattr(kb, "_embed_query", fail)
    else:
        monkeypatch.setattr(store, "search", fail)
    hits = await kb.search(session, query="退货时限", base_ids=[base.id], top_k=3)
    assert hits
    rows = (await session.execute(KbQuery.__table__.select())).all()
    assert len(rows) == 1
    assert rows[0].hits > 0
    assert rows[0].degraded == (
        "向量准备失败，退回全文" if stage == "embedding" else "向量库检索失败，使用全文结果"
    )
