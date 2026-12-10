"""知识库进阶：向量重排、重建切片、文档级权限、PDF/Word 解析。

这四项的共同点是"配了才生效"或"改完要重建"——最容易出现
"看起来做了、其实没生效"，所以每条都测行为而不是测配置项。
"""

from __future__ import annotations

import io
import json

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from eap.db.models import Base, KbBase, KbChunk, KbDoc
from eap.kb import service as kb
from eap.kb.embedding import blend, cosine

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


# ---------------------------------------------------------------- 向量打分


def test_cosine_bounds():
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert cosine([1, 0], [1, 0, 0]) == 0.0, "维度不同必须返回 0，不能静默算错"
    assert cosine([0, 0], [1, 1]) == 0.0


def test_blend_prefers_fulltext_when_weight_zero():
    assert blend(0.8, 0.0, 0.0) == 0.8
    assert blend(0.8, 1.0, 1.0) == 1.0
    mid = blend(0.5, 0.5, 0.5)
    assert mid == 0.5


def test_blend_clamps_weight():
    assert blend(1.0, 0.0, 2.0) == 0.0  # weight 被夹到 1 → 纯向量
    assert blend(1.0, 0.0, -1.0) == 1.0  # weight 被夹到 0 → 纯全文


# ---------------------------------------------------------------- 重建切片


@pytest.mark.asyncio
async def test_rebuild_applies_new_chunk_size(session):
    base = KbBase(id="kb_r", name="重建库", chunk_size=800, chunk_overlap=0)
    session.add(base)
    await session.commit()
    long_doc = "## 条款\n" + "供应商应在收到通知后 7 日内完成确认。" * 40  # 约 760 字，能在 60/800 之间拉开差距
    doc, _ = await kb.ingest(session, base=base, title="长制度", content=long_doc)
    before = doc.chunk_count
    assert before >= 1

    base.chunk_size = 60  # 调小 → 切片应变多
    await session.commit()
    stats = await kb.rebuild_base(session, base)

    assert stats["chunks"] > before, "调小切片后切片数应增加"
    rows = (await session.execute(KbChunk.__table__.select().where(KbChunk.base_id == base.id))).all()
    assert len(rows) == stats["chunks"]
    refreshed = await session.get(KbDoc, doc.id)
    assert refreshed is not None
    assert refreshed.chunk_count == stats["chunks"], "文档上的切片计数要同步更新"


@pytest.mark.asyncio
async def test_rebuild_is_idempotent(session):
    base = KbBase(id="kb_i", name="幂等库", chunk_size=100, chunk_overlap=10)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)

    a = await kb.rebuild_base(session, base)
    b = await kb.rebuild_base(session, base)
    assert a["chunks"] == b["chunks"], "同样参数重建两次，切片数必须一致"


# ---------------------------------------------------------------- 文档级权限


@pytest.mark.asyncio
async def test_doc_level_acl_filters_search(session):
    base = KbBase(id="kb_acl", name="权限库", chunk_size=300, chunk_overlap=0)
    session.add(base)
    await session.commit()
    pub, _ = await kb.ingest(session, base=base, title="公开制度", content=SAMPLE)

    # 同一内容不能重复入库（哈希去重），所以第二篇用不同内容
    secret_doc, _ = await kb.ingest(
        session, base=base, title="合同条款", content="## 价格\n单价 12.5 元，最低折扣 8 折，仅限采购部查看。"
    )
    secret_doc.restricted_roles = ["purchase_manager"]
    await session.commit()

    # 普通角色：只能搜到公开文档
    hits = await kb.search(session, query="采购", base_ids=[base.id], top_k=5, roles=["viewer"])
    assert all(h["doc_id"] == pub.id for h in hits), "受控文档不应出现在无权限用户的检索结果里"

    # 有权限角色：能搜到受控文档
    hits2 = await kb.search(session, query="折扣", base_ids=[base.id], top_k=5, roles=["purchase_manager"])
    assert any(h["doc_id"] == secret_doc.id for h in hits2), "有角色应能检索到受控文档"

    # 受控文档对无权限角色即便是精确关键词也搜不到
    hits3 = await kb.search(session, query="折扣", base_ids=[base.id], top_k=5, roles=["viewer"])
    assert hits3 == []


@pytest.mark.asyncio
async def test_acl_stored_as_list(session):
    base = KbBase(id="kb_a2", name="库2")
    session.add(base)
    await session.commit()
    doc, _ = await kb.ingest(session, base=base, title="t", content="## 小节\n正文内容。")
    doc.restricted_roles = ["role_a", "role_b"]
    await session.commit()

    raw = (await session.execute(KbDoc.__table__.select().where(KbDoc.id == doc.id))).mappings().first()
    assert raw is not None
    value = raw["restricted_roles"]
    if isinstance(value, str):
        value = json.loads(value)
    assert value == ["role_a", "role_b"]


# ---------------------------------------------------------------- 文件解析


def _make_docx() -> bytes:
    import docx

    d = docx.Document()
    d.add_heading("采购合同", level=1)
    d.add_paragraph("本合同的付款周期为 30 天。")
    d.add_heading("违约条款", level=2)
    d.add_paragraph("逾期付款按日万分之五计罚。")
    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "条款"
    table.cell(0, 1).text = "金额"
    table.cell(1, 0).text = "违约金"
    table.cell(1, 1).text = "5000"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _make_pdf() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Purchase return window is 7 days.", fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def test_extract_docx_keeps_headings_and_tables():
    from eap.kb.extract import extract

    text, note = extract("合同.docx", _make_docx())
    assert "# 采购合同" in text, "Word 标题样式应还原成 Markdown 标题（切片才能分节）"
    assert "## 违约条款" in text
    assert "违约金 | 5000" in text, "表格应转成可检索的文本"
    assert "表格" in note


def test_extract_pdf_text():
    from eap.kb.extract import extract

    text, _note = extract("a.pdf", _make_pdf())
    assert "7 days" in text


def test_extract_rejects_legacy_doc_and_unknown():
    from eap.kb.extract import ExtractError, extract

    with pytest.raises(ExtractError):
        extract("old.doc", b"\xd0\xcf\x11\xe0")
    with pytest.raises(ExtractError):
        extract("x.exe", b"MZ")


def test_extract_plain_text_fallback_encoding():
    from eap.kb.extract import extract

    gbk = "退货时限为 7 日".encode("gb18030")
    text, _ = extract("说明.txt", gbk)
    assert "7 日" in text, "GBK 文本要能正确解码（否则中文全是乱码）"


# ---------------------------------------------------------------- 向量重排（桩）


@pytest.mark.asyncio
async def test_vector_rerank_changes_order(session, monkeypatch):
    """证明"向量真的参与了排序"，而不是只存了字段。

    用桩 provider：把"退货"映射到向量 [1,0]，"审批"映射到 [0,1]。
    查询"退货"时，即使全文分数相近，含"退货"的切片也应被顶上来。
    """
    from eap.kb import embedding as emb

    base = KbBase(id="kb_vec", name="向量库", retrieval_mode="hybrid", chunk_size=300, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="制度", content=SAMPLE)

    # 给所有切片写入向量：按是否含"退货"区分
    rows = (await session.execute(KbChunk.__table__.select().where(KbChunk.base_id == base.id))).all()
    for r in rows:
        text = r.text
        vec = [1.0, 0.0] if "退货" in text else [0.0, 1.0]
        await session.execute(KbChunk.__table__.update().where(KbChunk.id == r.id).values(embedding=vec))
    await session.commit()

    class StubProvider:
        async def embed(self, texts):
            return [[1.0, 0.0] for _ in texts]

    async def fake_resolve(_session, _settings):
        return StubProvider()

    monkeypatch.setattr(emb, "resolve_provider", fake_resolve)
    # service 里是局部 import，需同时替换 service 引用的模块属性
    import eap.kb.service as svc

    fake_settings = type("S", (), {"embedding": type("E", (), {"weight": 0.9})()})()
    monkeypatch.setattr(svc, "get_settings", lambda: fake_settings, raising=False)

    hits = await kb.search(session, query="退货", base_ids=[base.id], top_k=3, roles=[])
    assert hits, "应至少命中一条"
    assert "退货" in hits[0]["text"], "向量重排后，与查询语义相同的切片应排第一"
    assert hits[0]["vec"] is not None, "启用向量时应返回向量分（便于排障）"


@pytest.mark.asyncio
async def test_vector_supplements_when_fulltext_misses(session, monkeypatch):
    """全文零命中时，向量必须能把候选补进来。

    这是"语义检索"真正的价值所在：用户说"货物退回去的期限"，
    正文里根本没有"退货"这个词，全文一条都召回不了。
    """
    from eap.kb import embedding as emb

    base = KbBase(id="kb_sup", name="补召回库", retrieval_mode="hybrid", chunk_size=400, chunk_overlap=0)
    session.add(base)
    await session.commit()
    await kb.ingest(session, base=base, title="退货制度", content=SAMPLE)

    rows = (await session.execute(KbChunk.__table__.select().where(KbChunk.base_id == base.id))).all()
    for r in rows:
        session_ok = "7 日" in r.text
        await session.execute(
            KbChunk.__table__.update()
            .where(KbChunk.id == r.id)
            .values(embedding=[1.0, 0.0] if session_ok else [0.0, 1.0])
        )
    await session.commit()

    class Stub:
        async def embed(self, texts):
            return [[1.0, 0.0] for _ in texts]

    async def fake_resolve(_s, _st):
        return Stub()

    monkeypatch.setattr(emb, "resolve_provider", fake_resolve)
    fake_settings = type("S", (), {"embedding": type("E", (), {"weight": 0.6})()})()
    import eap.kb.service as svc

    monkeypatch.setattr(svc, "get_settings", lambda: fake_settings, raising=False)

    # 这句话里的词在原文中一个都没有
    hits = await kb.search(session, query="货物退回去的期限", base_ids=[base.id], top_k=3, roles=[])
    assert hits, "全文零命中时，向量补召回必须把相似切片找出来"
    assert "7 日" in hits[0]["text"], "补召回应按向量相似度排在最前"
    assert (hits[0]["vec"] or 0) > 0.5
