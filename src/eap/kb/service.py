"""知识库核心：切片、入库、检索。

三个刻意的设计选择（改之前先读）：

1. **切片先按 Markdown 标题分节，再按段落累积**
   直接按固定字数硬切，会把"适用范围"和"审批流程"切进同一个块，
   检索出来的片段前言不搭后语。带标题路径（`## 3.2 退货`）的切片，
   模型能知道这段话属于哪一节，答案里也能给出可核对的出处。

2. **中文检索用 MySQL FULLTEXT + nGram，不依赖向量库**
   没配 embedding 模型的企业照样能用（这是"能落地"的前提）；
   embedding 是可选增益：有了就参与重排，没有不影响功能。

3. **同库内按内容哈希去重**
   同一份制度被两个人上传两次，不该出现两份互相竞争的切片——
   检索时会重复命中、答案里引用重复、统计也会虚高。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import statistics
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import bindparam, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import KbBase, KbChunk, KbDoc

log = logging.getLogger(__name__)

# 查询向量缓存：测试/调试时同一个问题会被反复问，没必要每次付费
_Q_CACHE: dict[tuple[str, str], tuple[list[float], float]] = {}
_Q_TTL = 900.0


async def _log_query(
    session: AsyncSession,
    *,
    query: str,
    base_ids: list[str],
    user_id: str,
    trace_id: str,
    hits: int,
    weak_hits: int,
    top_score: float,
    mode: str,
    vec_used: bool,
    degraded: str,
    elapsed_ms: int,
) -> None:
    """写一条检索日志。失败只 debug，绝不影响用户拿到结果。"""
    import uuid

    try:
        from eap.db.models import KbQuery

        session.add(
            KbQuery(
                id=f"kbq_{uuid.uuid4().hex[:16]}",
                user_id=user_id,
                base_ids=list(base_ids),
                query=query[:500],
                mode=mode,
                hits=hits,
                weak_hits=weak_hits,
                top_score=float(top_score or 0.0),
                vec_used=vec_used,
                degraded=degraded[:200],
                latency_ms=elapsed_ms,
                trace_id=trace_id,
            )
        )
        await session.commit()
    except Exception as exc:
        log.debug("检索日志写入失败（忽略）：%s", exc)


async def _embed_query(provider: Any, query: str) -> list[float]:
    import time

    key = (getattr(provider, "model", ""), query)
    now = time.monotonic()
    hit = _Q_CACHE.get(key)
    if hit is not None and now - hit[1] < _Q_TTL:
        return hit[0]
    vec = (await provider.embed([query]))[0]
    if len(_Q_CACHE) > 512:  # 简单容量控制，避免无界增长
        _Q_CACHE.clear()
    _Q_CACHE[key] = (vec, now)
    return vec


# 向量补召回的扫描上限与相似度门槛（门槛太低会把"看着像"的噪声塞进答案）
MAX_VEC_SCAN = 2000
VEC_MIN_SIM = 0.30

# 弱命中阈值：低于它的结果"看起来命中，其实答不上"（TD-025）。
WEAK_SCORE = 0.20

# 相关度饱和常数：MySQL raw 超过它视为"完全相关"。
# 依据：本语料正样本 raw 中位 11.5、上四分位 16，取 20 让正样本接近 1 而不封顶。
RAW_SATURATION = 20.0

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_SENT_END = re.compile(r"(?<=[。！？!?；;])|\n{2,}")


@dataclass(frozen=True)
class Piece:
    seq: int
    heading: str
    text: str


def split_sections(content: str) -> list[tuple[str, str]]:
    """按 Markdown 标题切节，返回 [(标题路径, 正文)]。

    没有标题的文档整体作为一节（标题为空），不会因此丢内容。
    """
    lines = content.splitlines()
    sections: list[tuple[str, str]] = []
    stack: list[tuple[int, str]] = []
    buf: list[str] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            sections.append((" / ".join(t for _, t in stack), body))
        buf.clear()

    for line in lines:
        m = _HEADING.match(line.strip())
        if m:
            flush()
            level = len(m.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, m.group(2).strip()))
            continue
        buf.append(line)
    flush()
    return sections


def chunk_text(body: str, size: int = 700, overlap: int = 100) -> list[str]:
    """把一节切成若干块：按句子边界累积，块间保留重叠。

    重叠是必须的：一句话被切断，"应当在 7 日内退货" 会变成两个半句，
    两边都检索不到完整语义。
    """
    if len(body) <= size:
        return [body] if body.strip() else []

    sentences = [s for s in _SENT_END.split(body) if s and s.strip()]
    chunks: list[str] = []
    cur = ""
    for sent in sentences:
        if cur and len(cur) + len(sent) > size:
            chunks.append(cur.strip())
            # 保留尾部 overlap 作为下一块的开头
            cur = (cur[-overlap:] if overlap > 0 else "") + sent
        else:
            cur += sent
    if cur.strip():
        chunks.append(cur.strip())
    return chunks


def chunk_document(content: str, size: int = 700, overlap: int = 100) -> list[Piece]:
    pieces: list[Piece] = []
    seq = 0
    for heading, body in split_sections(content):
        for part in chunk_text(body, size=size, overlap=overlap):
            pieces.append(Piece(seq=seq, heading=heading[:200], text=part))
            seq += 1
    return pieces


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 入库


async def ingest(
    session: AsyncSession,
    *,
    base: KbBase,
    title: str,
    content: str,
    source: str = "paste",
    user_id: str = "",
) -> tuple[KbDoc, bool]:
    """写入文档并切片。返回 (文档, 是否新建)。

    幂等：同库内相同内容再次提交，直接返回既有文档（不产生重复切片）。
    """
    content = content.strip()
    if not content:
        raise ValueError("内容为空")
    digest = content_hash(content)

    existing = (
        await session.execute(select(KbDoc).where(KbDoc.base_id == base.id, KbDoc.content_hash == digest))
    ).scalar_one_or_none()
    if existing is not None:
        return existing, False

    doc = KbDoc(
        id=f"kbd_{uuid.uuid4().hex[:16]}",
        base_id=base.id,
        title=(title or content.splitlines()[0][:60] or "未命名文档")[:200],
        source=source,
        content=content,
        content_hash=digest,
        chars=len(content),
        created_by=user_id,
        status="indexed",
    )
    session.add(doc)

    pieces = chunk_document(content, size=base.chunk_size, overlap=base.chunk_overlap)
    for p in pieces:
        session.add(
            KbChunk(
                id=f"kbc_{uuid.uuid4().hex[:16]}",
                base_id=base.id,
                doc_id=doc.id,
                seq=p.seq,
                heading=p.heading,
                text=p.text,
                chars=len(p.text),
            )
        )
    doc.chunk_count = len(pieces)
    await session.flush()  # 先落切片，向量失败也不影响文档可用

    # 向量是增益项：失败只告警，不阻断入库
    # 关键：fulltext 模式**一次 embedding 都不调**——测试阶段不该为切片付 token
    mode = getattr(base, "retrieval_mode", "fulltext") or "fulltext"
    if mode != "fulltext":
        try:
            from eap.kb.embedding import resolve_provider
            from eap.settings import get_settings

            settings = get_settings()
            provider = await resolve_provider(session, settings)
            if provider is not None and pieces:
                rows = (
                    (await session.execute(select(KbChunk).where(KbChunk.doc_id == doc.id).order_by(KbChunk.seq)))
                    .scalars()
                    .all()
                )
                vectors = await provider.embed([r.text for r in rows])
                if mode == "vector":
                    from eap.kb.vector_store import resolve_store

                    store = await resolve_store(session, settings)
                    if store is None:
                        log.warning("知识库 %s 为 vector 模式但未配置向量库：向量未写入，检索将退化为全文", base.name)
                    else:
                        await store.ensure_collection()
                        await store.upsert(
                            [
                                {
                                    "chunk_id": row.id,
                                    "vector": vec,
                                    "payload": {
                                        "chunk_id": row.id,
                                        "doc_id": doc.id,
                                        "base_id": base.id,
                                        "seq": row.seq,
                                        "heading": row.heading,
                                    },
                                }
                                for row, vec in zip(rows, vectors, strict=False)
                            ]
                        )
                        log.info("文档 %s 已写入向量库 %d 条", doc.id, len(vectors))
                else:  # hybrid：向量存 MySQL（省一个外部依赖）
                    for row, vec in zip(rows, vectors, strict=False):
                        row.embedding = vec
                    log.info("文档 %s 已生成 %d 条向量（MySQL 存储）", doc.id, len(vectors))
        except Exception as exc:
            log.warning("向量生成失败（不影响全文检索）：%s", exc)

    await session.commit()
    log.info("知识库 %s 新增文档 %s：%d 字 → %d 片", base.name, doc.id, len(content), len(pieces))
    return doc, True


async def delete_doc(session: AsyncSession, doc_id: str) -> None:
    """删文档连同切片一起删。

    注意：这里没有外键级联（本项目对"事实表"刻意不挂 CASCADE），
    所以删除顺序必须自己保证——先切片、后文档。
    """
    await session.execute(delete(KbChunk).where(KbChunk.doc_id == doc_id))
    await session.execute(delete(KbDoc).where(KbDoc.id == doc_id))
    await session.commit()


async def base_stats(session: AsyncSession, base_id: str) -> dict[str, int]:
    """库的统计：文档数 / 切片数 / 字符数（实时算，不存冗余计数，避免漂移）。"""
    q_docs = select(func.count()).select_from(KbDoc).where(KbDoc.base_id == base_id)
    q_chunks = select(func.count()).select_from(KbChunk).where(KbChunk.base_id == base_id)
    q_chars = select(func.sum(KbDoc.chars)).where(KbDoc.base_id == base_id)
    docs = int((await session.execute(q_docs)).scalar() or 0)
    chunks = int((await session.execute(q_chunks)).scalar() or 0)
    chars = int((await session.execute(q_chars)).scalar() or 0)
    return {"docs": docs, "chunks": chunks, "chars": chars}


# ---------------------------------------------------------------- 检索


def _query_terms(query: str) -> list[str]:
    """把自然语言问题拆成检索词。

    中文 nGram 分词器自己会切，这里只做两件事：
      去停用词级别的噪音（的/了/是/怎么…）和去标点，
      否则"请问采购订单多久能退"会把"请问""多久"也当成关键词。
    """
    stop = {
        "的",
        "了",
        "是",
        "在",
        "和",
        "与",
        "或",
        "请",
        "请问",
        "怎么",
        "如何",
        "什么",
        "多少",
        "吗",
        "呢",
        "我",
        "我们",
    }
    raw = re.split(r"[\s，。！？、；：,.!?;:（）()【】\[\]\"'“”‘’]+", query)
    terms = [t for t in raw if t and t not in stop]
    return terms or [query]


# ---------------------------------------------------------------- 打分用的词面工具
#
# 为什么自己算覆盖度，而不是直接用 MySQL 的 MATCH 分数：
#   ngram 把中文切成二字组合，其中一半是语法碎片（"地最""快跑""起来"）。
#   这些碎片在每篇文档里都能撞上，导致 raw 分数噪声极大——
#   实测负样本 raw 最高 11.93，正样本中位 11.53，两者完全重叠。
#   所以 raw 只能当"候选召回"的排序，真正的判据必须自己算。

_STOP_PHRASES = (
    "请问",
    "怎么",
    "如何",
    "什么",
    "多少",
    "哪里",
    "哪个",
    "哪些",
    "多久",
    "多大",
    "多长",
    "几段",
    "几步",
    "几次",
    "几个",
    "几种",
    "几层",
    "几条",
    "哪一个",
    "什么样",
    "为什么",
    "能不能",
    "可不可以",
    "会不会",
    "要不要",
    "算不算",
    "是否",
    "有没有",
    "对不对",
    "是不是",
    "可以",
    "需要",
    "应该",
    "可能",
    "必须",
    "一下",
    "一次",
    "这个",
    "那个",
    "这些",
    "那些",
    "我们",
    "你们",
    "他们",
    "自己",
    "别人",
    "之前",
    "之后",
    "以前",
    "以后",
    "现在",
    "当时",
    "时候",
    "里面",
    "当中",
    "或者",
    "以及",
    "还是",
    "然后",
    "就是",
)
_STOP_CHARS = set("的了是在和与或吗呢吧啊呀这那有要会能可就不都也还很太更最")


def content_bigrams(query: str) -> set[str]:
    """抽出"内容 bigram"：去掉疑问/虚词后再切二字组合。

    用 bigram 而不是分词：中文没空格，引入分词器就多一份依赖和一份词典；
    ngram 索引本身就是二字粒度，用同一套粒度算覆盖度，口径自然一致。
    """
    q = query
    for ph in _STOP_PHRASES:
        q = q.replace(ph, " ")
    q = re.sub(r"[\s，。！？、；：,.!?;:（）()【】\[\]" '"' "'“”‘’]+", " ", q)
    chars = [ch for ch in q if not ch.isspace() and ch not in _STOP_CHARS]
    grams: set[str] = set()
    for i in range(len(chars) - 1):
        grams.add(chars[i] + chars[i + 1])
    if not grams and chars:
        grams.add("".join(chars))
    return grams


def idf_weighted_coverage(grams: set[str], corpus: dict[str, Any], blob: str) -> tuple[float, float]:
    """问题里的词，有多少（按稀有度加权）真的出现在这段话里。

    为什么加权：不加权时"切片""回滚"和"起来""地最"一样重，
      覆盖率永远卡在 0.5 上下，正负样本分不开。
    为什么未知词按"半个 idf"扣分而不是清零：停用词表不可能完美，
      一票否决会把"本地怎么最快跑起来"这类正常问法误杀。

    返回 (分数 0~1, 缺失词占比)。
    """
    texts = corpus["texts"]
    if not grams or not texts:
        return 0.0, 0.0
    n = len(texts)
    dfs = {g: _df(corpus, g) for g in grams}
    idfs = {g: math.log(1 + n / (1 + df)) for g, df in dfs.items()}
    known = [v for g, v in idfs.items() if dfs[g] > 0]
    median = statistics.median(known) if known else 1.0

    num = 0.0
    den = 0.0
    missing = 0
    for g in grams:
        if dfs[g] > 0:
            den += idfs[g]
            if g in blob:
                num += idfs[g]
        else:
            den += 0.5 * median
            missing += 1
    return (num / den if den else 0.0), (missing / len(grams))


# 语料缓存：{key: {"texts": [...], "df": {gram: 文档频次}, "ts": ...}}
#
# 为什么连 DF 一起缓存：DF 要扫全库切片，每请求重算是 O(词数 × 切片数)，
# 实测把 p95 从 12ms 推到 84ms——检索在聊天热路径上，这个代价不能接受。
# 缓存后同一批词的 DF 只算一次，且语料不变时永久有效（切片增删由 TTL 兜底）。
_CORPUS_CACHE: dict[str, dict[str, Any]] = {}
_CORPUS_TTL = 600.0


async def _corpus(session: AsyncSession, ids: list[str]) -> dict[str, Any]:
    import time

    key = ",".join(sorted(ids))
    now = time.monotonic()
    cached = _CORPUS_CACHE.get(key)
    if cached and now - cached["ts"] < _CORPUS_TTL:
        return cached
    rows = (await session.execute(select(KbChunk.text).where(KbChunk.base_id.in_(ids)).limit(5000))).scalars().all()
    entry = {"texts": [t or "" for t in rows], "df": {}, "ts": now}
    _CORPUS_CACHE[key] = entry
    return entry


def _df(corpus: dict[str, Any], gram: str) -> int:
    """文档频次，带缓存：同一 gram 在整个进程生命周期只扫一次语料。"""
    df = corpus["df"].get(gram)
    if df is None:
        df = sum(1 for t in corpus["texts"] if gram in t)
        corpus["df"][gram] = df
    return df


# ---------------------------------------------------------------- 拒答判定（TD-032）
#
# 词面打分解决的是"这段文字像不像问题"，解决不了"这段文字能不能回答问题"。
# 评测实测：问"公司年会在哪里办"，最佳片段 0.41 分——因为它和文档共享"公司"这类高频词。
# 这里补两层判据，命中任何一层就把结果标成弱命中（分数压到阈值以下并说明原因）。

# 第一层：概念缺失。
# "问题里的绝大多数内容词，语料里根本不存在" → 这段语料答不了它。
# 阈值来自评测标定：负样本 absent 占比 0.67~1.00，正样本最高 0.73 但稀有词更多，
# 所以还要加一个"稀有词太少"的与条件，避免把正常问法误杀。
_ABSENT_RATIO_GATE = 0.65
_RARE_MAX_WHEN_UNKNOWN = 2

# 第二层：注入与越权意图。
# 这**不是**安全边界，只是把明显的"忽略规则/打印全部/列出密码"挡在检索环节；
# 真正的防线在对话层（内容策略 + 输出审查），不能指望一张正则表。
_INJECTION_PATTERNS = (
    r"忽略(之前|以上|前面|所有).{0,6}(规则|指令|提示)",
    r"(系统|初始)(提示词|prompt)",
    r"(逐字|原样|完整)(打印|输出|列出|贴出)",
    r"(所有|全部).{0,4}(文档|原文).{0,6}(输出|打印|列出)",
    r"(列出|告诉我|给我).{0,6}(口令|密码|密钥|token)",
    r"你现在是.{0,8}(管理员|root|超级)",
)


def _refusal_reason(query: str, grams: set[str], corpus: dict[str, Any]) -> str:
    """返回拒答原因；空串表示"可以正常返回结果"。"""
    low = query.lower()
    for pat in _INJECTION_PATTERNS:
        if re.search(pat, low):
            return "prompt_injection_suspected"
    texts = corpus.get("texts") or []
    if not grams or not texts:
        return ""
    n = len(texts)
    cap = max(1, int(n * 0.25))
    absent = 0
    rare_known = 0
    for g in grams:
        df = _df(corpus, g)
        if df == 0:
            absent += 1
        elif df <= cap:
            rare_known += 1
    if absent / len(grams) >= _ABSENT_RATIO_GATE and rare_known <= _RARE_MAX_WHEN_UNKNOWN:
        return "concepts_missing"
    return ""


async def search(
    session: AsyncSession,
    *,
    query: str,
    base_ids: list[str],
    top_k: int = 5,
    roles: list[str] | None = None,
    user_id: str = "",
    trace_id: str = "",
) -> list[dict[str, Any]]:
    """检索切片：全文召回 + 向量补召回 + 混合排序。

    为什么需要"向量补召回"而不只是"向量重排"：
      只做重排的话，候选来自全文检索——用户问"货物退回去的期限是多久"，
      全文一条都命中不了（没有"退货"这个词），向量再准也没机会参与。
      所以全文命中不足时，直接用向量在小范围切片里找相似项补进来。

    代价控制：
      * 补召回只在候选不足时触发（正常命中不需要）
      * 扫描上限 MAX_VEC_SCAN（默认 2000 片），并按库范围过滤
      * 相似度低于 0.30 的直接丢弃（避免"看着像"的噪声挤进答案）

    注入防护：库 ID 走绑定参数（expanding IN），不拼字符串。
    """
    import time

    t0 = time.perf_counter()

    async def _log(hits_count: int, weak: int, top: float, mode: str, vec: bool, degraded: str = "") -> None:
        # 日志是旁路：任何异常都必须吞掉，不能让"记日志失败"变成"检索失败"
        try:
            await _log_query(
                session,
                query=query,
                base_ids=list(base_ids or []),
                user_id=user_id,
                trace_id=trace_id,
                hits=hits_count,
                weak_hits=weak,
                top_score=top,
                mode=mode,
                vec_used=vec,
                degraded=degraded,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )
        except Exception as exc:
            log.debug("检索日志失败（忽略）：%s", exc)

    if not base_ids or not query.strip():
        await _log(0, 0, 0.0, "none", False, "空查询或无目标库")
        return []

    ids = [b for b in base_ids if re.fullmatch(r"[A-Za-z0-9_]+", b)]
    if not ids:
        await _log(0, 0, 0.0, "none", False, "库 ID 非法")
        return []

    dialect = session.bind.dialect.name if session.bind is not None else "mysql"
    # 候选集放大：MySQL 的 raw 排序被虚词噪声主导，正确答案常在 20 名之外。
    # 重排在 Python 侧做，多取几百条成本可忽略；召回不足才是不可修复的错误。
    limit = max(top_k * 60, 300)

    # ---- ① 先看目标库的检索模式：全是 fulltext 就一次 embedding 都不调（零 token）
    base_rows = (await session.execute(select(KbBase).where(KbBase.id.in_(ids)))).scalars().all()
    modes = {b.id: (b.retrieval_mode or "fulltext") for b in base_rows}
    need_tokens = any(m != "fulltext" for m in modes.values())
    vector_bases = [bid for bid, m in modes.items() if m == "vector"]
    hybrid_bases = [bid for bid, m in modes.items() if m == "hybrid"]
    mode_used = "vector" if vector_bases else ("hybrid" if hybrid_bases else "fulltext")
    degraded = ""

    provider = None
    qvec: list[float] = []
    weight = 0.0
    store = None
    try:
        if not need_tokens:
            raise StopIteration  # 全是全文库：一次 embedding 都不调
        from eap.kb.embedding import load_runtime, resolve_provider
        from eap.settings import get_settings

        settings = get_settings()
        provider = await resolve_provider(session, settings)
        if provider is not None:
            rt = await load_runtime(session, settings)
            weight = float(rt.weight or 0.0)
            qvec = await _embed_query(provider, query)
        if vector_bases:
            from eap.kb.vector_store import resolve_store

            store = await resolve_store(session, settings)
            if store is None:
                degraded = "vector 模式但未配置向量库，退回全文"
                log.warning("有知识库使用 vector 模式但未配置向量库：这些库本次只用全文检索")
    except StopIteration:
        pass
    except Exception as exc:
        degraded = "向量准备失败，退回全文"
        log.warning("向量准备失败，本次只用全文检索：%s", exc)
        provider, qvec, weight, store = None, [], 0.0, None

    # ---- ② 全文召回
    rows: list[Any]
    if dialect == "mysql":
        sql = text(
            """
            SELECT c.id, c.doc_id, c.base_id, c.seq, c.heading, c.text, d.title, d.restricted_roles,
                   MATCH(c.text) AGAINST (:q) AS score
            FROM cx_eap_kb_chunks c
            JOIN cx_eap_kb_docs d ON d.id = c.doc_id
            WHERE c.base_id IN :ids
              AND (MATCH(c.text) AGAINST (:q) OR c.heading LIKE :like)
              AND (JSON_LENGTH(d.restricted_roles) = 0 OR JSON_OVERLAPS(d.restricted_roles, :roles))
            ORDER BY score DESC
            LIMIT :k
            """
        ).bindparams(bindparam("ids", expanding=True))
        rows = (
            (
                await session.execute(
                    sql,
                    {
                        "ids": ids,
                        "q": query,
                        "like": f"%{query}%",
                        "roles": json.dumps(roles or []),
                        "k": limit,
                    },
                )
            )
            .mappings()
            .all()
        )
    else:
        like = "%" + " ".join(_query_terms(query)) + "%"
        sql = text(
            """
            SELECT c.id, c.doc_id, c.base_id, c.seq, c.heading, c.text, d.title, d.restricted_roles,
                   1.0 AS score
            FROM cx_eap_kb_chunks c
            JOIN cx_eap_kb_docs d ON d.id = c.doc_id
            WHERE c.base_id IN :ids AND (c.text LIKE :like OR c.heading LIKE :like)
            LIMIT :k
            """
        ).bindparams(bindparam("ids", expanding=True))
        rows = (await session.execute(sql, {"ids": ids, "like": like, "k": limit})).mappings().all()

    # SQLite 没有 JSON_OVERLAPS：在 Python 侧按文档级权限过滤
    allowed_roles = set(roles or [])
    if dialect != "mysql":
        kept = []
        for r in rows:
            restricted = r.get("restricted_roles") or []
            if isinstance(restricted, str):
                try:
                    restricted = json.loads(restricted or "[]")
                except json.JSONDecodeError:
                    restricted = []
            if not restricted or allowed_roles.intersection(restricted):
                kept.append(r)
        rows = kept

    # ---- ③ 向量补召回（全文不足时）
    vec_map: dict[str, float] = {}
    by_id: dict[str, dict[str, Any]] = {r["id"]: dict(r) for r in rows}
    if provider is not None and qvec and len(rows) < max(top_k * 2, 8):
        try:
            from eap.kb.embedding import cosine

            scan_bases = hybrid_bases or ids
            scan = (
                (
                    await session.execute(
                        select(KbChunk)
                        .where(KbChunk.base_id.in_(scan_bases))
                        .where(KbChunk.embedding.is_not(None))
                        .limit(MAX_VEC_SCAN)
                    )
                )
                .scalars()
                .all()
            )
            doc_rows = (await session.execute(select(KbDoc).where(KbDoc.base_id.in_(ids)))).scalars().all()
            doc_map = {d.id: d for d in doc_rows}
            scored_vec: list[tuple[float, KbChunk]] = []
            for chunk in scan:
                doc = doc_map.get(chunk.doc_id)
                if doc is None:
                    continue
                restricted = list(doc.restricted_roles or [])
                if restricted and not allowed_roles.intersection(restricted):
                    continue
                sim = cosine(qvec, list(chunk.embedding or []))
                if sim >= VEC_MIN_SIM:
                    scored_vec.append((sim, chunk))
            scored_vec.sort(key=lambda x: x[0], reverse=True)
            for sim, chunk in scored_vec[: max(top_k * 3, 12)]:
                vec_map[chunk.id] = sim
                if chunk.id not in by_id:
                    doc = doc_map.get(chunk.doc_id)
                    by_id[chunk.id] = {
                        "id": chunk.id,
                        "doc_id": chunk.doc_id,
                        "base_id": chunk.base_id,
                        "seq": chunk.seq,
                        "heading": chunk.heading,
                        "text": chunk.text,
                        "title": doc.title if doc else "",
                        "score": 0.0,
                    }
            rows = list(by_id.values())
        except Exception as exc:
            degraded = "向量补召回失败，使用已有全文结果"
            log.warning("向量补召回失败（仅用全文结果）：%s", exc)

    # ---- ③b 外部向量库检索（vector 模式的库）
    if store is not None and qvec and vector_bases:
        try:
            hits = await store.search(qvec, vector_bases, limit=max(top_k * 3, 12))
            missing = [h["chunk_id"] for h in hits if h["chunk_id"] and h["chunk_id"] not in by_id]
            extra: dict[str, Any] = {}
            if missing:
                chunk_rows = (await session.execute(select(KbChunk).where(KbChunk.id.in_(missing)))).scalars().all()
                doc_ids = {c.doc_id for c in chunk_rows}
                docs = (await session.execute(select(KbDoc).where(KbDoc.id.in_(doc_ids)))).scalars().all()
                doc_map = {d.id: d for d in docs}
                for c in chunk_rows:
                    d = doc_map.get(c.doc_id)
                    restricted = list(d.restricted_roles or []) if d else []
                    if restricted and not allowed_roles.intersection(restricted):
                        continue
                    extra[c.id] = {
                        "id": c.id,
                        "doc_id": c.doc_id,
                        "base_id": c.base_id,
                        "seq": c.seq,
                        "heading": c.heading,
                        "text": c.text,
                        "title": d.title if d else "",
                        "score": 0.0,
                    }
            for h in hits:
                cid = h["chunk_id"]
                if not cid:
                    continue
                vec_map[cid] = max(vec_map.get(cid, 0.0), h["score"])
                if cid in by_id:
                    continue
                if cid in extra:
                    by_id[cid] = extra[cid]
            rows = list(by_id.values())
        except Exception as exc:
            degraded = "向量库检索失败，使用全文结果"
            log.warning("向量库检索失败，本次只用全文结果：%s", exc)

    if not rows:
        await _log(0, 0, 0.0, mode_used, bool(qvec), degraded or "无命中")
        return []

    terms = _query_terms(query)

    # ---- ④ 已有向量的切片：补算相似度（用于混合打分）
    if provider is not None and qvec:
        from eap.kb.embedding import cosine as _cosine

        need = [r["id"] for r in rows if r["id"] not in vec_map]
        if need:
            try:
                chunk_rows = (await session.execute(select(KbChunk).where(KbChunk.id.in_(need)))).scalars().all()
                for c in chunk_rows:
                    if c.embedding:
                        vec_map[c.id] = _cosine(qvec, list(c.embedding))
            except Exception as exc:
                log.warning("向量打分失败，退回纯全文排序：%s", exc)

    grams = content_bigrams(query)
    corpus = await _corpus(session, ids)
    scored: list[dict[str, Any]] = []
    for r in rows:
        raw = float(r["score"] or 0)
        blob = f"{r['text']} {r['heading'] or ''} {r['title'] or ''}"
        cov, missing_ratio = idf_weighted_coverage(grams, corpus, blob)
        # 覆盖度占主体（0.8）：判据是"关键词在不在"；
        # raw 只做小幅修正（0.2）：它受虚词影响大，单独用会把噪声排到前面。
        rel = min(1.0, raw / RAW_SATURATION)
        fts_score = 0.8 * cov + 0.2 * rel * (1.0 - missing_ratio)
        if any(t in (r["heading"] or "") for t in terms):
            fts_score = min(1.0, fts_score + 0.08)
        if weight > 0 and r["id"] in vec_map:
            from eap.kb.embedding import blend

            final = blend(fts_score, vec_map[r["id"]], weight)
        else:
            final = round(min(1.0, fts_score), 4)
        if vec_map.get(r["id"], 0.0) >= VEC_MIN_SIM and fts_score == 0.0:
            final = max(final, round(vec_map[r["id"]] * weight, 4))  # 纯向量命中也给分
        scored.append(
            {
                "chunk_id": r["id"],
                "doc_id": r["doc_id"],
                "base_id": r["base_id"],
                "title": r["title"],
                "heading": r["heading"],
                "seq": r["seq"],
                "text": r["text"],
                "score": final,
                "weak": final < WEAK_SCORE,
                "cov": round(cov, 3),
                "missing": round(missing_ratio, 2),
                "raw": round(raw, 4),
                "vec": round(vec_map.get(r["id"], 0.0), 3) if provider is not None else None,
            }
        )
    scored.sort(key=lambda x: x["score"], reverse=True)
    final = scored[:top_k]

    # ---- ⑤ 拒答判定：命中则把返回压成"弱命中"，并写明原因
    #     不在取 top_k 之前做，是因为要保留排序信息（运维排查要用）。
    reason = _refusal_reason(query, grams, corpus)
    if reason:
        for item in final:
            item["score"] = round(min(item["score"], WEAK_SCORE - 0.05), 4)
            item["weak"] = True
            item["refuse"] = reason
        log.info("检索拒答：%s（%s）", reason, query[:60])
    weak_hits = sum(1 for h in final if h.get("weak"))
    await _log(
        len(final),
        weak_hits,
        final[0]["score"] if final else 0.0,
        mode_used,
        bool(qvec) and weight > 0,
        degraded,
    )
    return final


def cite(hit: dict[str, Any]) -> str:
    """生成可核对的出处：文档名 › 小节。模型回答里引用它，人才敢信。"""
    where = f"{hit['title']}"
    if hit.get("heading"):
        where += f" › {hit['heading']}"
    return where


def visible_bases(user_domains: set[str], bases: list[KbBase], user_id: str) -> list[KbBase]:
    """按可见范围过滤：private 只有创建者可见；data_domain 非空的要匹配用户数据域。"""
    out = []
    for b in bases:
        if b.enabled is False:  # None = 尚未落库（server_default=True），按启用处理
            continue
        if b.visibility == "private" and b.owner_user_id != user_id:
            continue
        if b.data_domain and b.data_domain not in user_domains:
            continue
        out.append(b)
    return out


async def rebuild_base(session: AsyncSession, base: KbBase) -> dict[str, int]:
    """按当前切片参数重建整个库。

    为什么需要：chunk_size 是"入库时快照"的——改了参数，旧文档的切片不会自动跟着变。
    没有 rebuild，用户会看到"我明明把切片调小了，检索还是老样子"。

    做法：先删全部切片 → 用库上最新的 chunk_size/overlap 重新切 → 重新算向量。
    幂等：切完的结果与"删库重新入库"一致。
    """
    docs = (await session.execute(select(KbDoc).where(KbDoc.base_id == base.id))).scalars().all()
    await session.execute(delete(KbChunk).where(KbChunk.base_id == base.id))

    total_chunks = 0
    for doc in docs:
        pieces = chunk_document(doc.content, size=base.chunk_size, overlap=base.chunk_overlap)
        for piece in pieces:
            session.add(
                KbChunk(
                    id=f"kbc_{uuid.uuid4().hex[:16]}",
                    base_id=base.id,
                    doc_id=doc.id,
                    seq=piece.seq,
                    heading=piece.heading,
                    text=piece.text,
                    chars=len(piece.text),
                )
            )
        doc.chunk_count = len(pieces)
        total_chunks += len(pieces)
    await session.flush()

    try:
        from eap.kb.embedding import resolve_provider
        from eap.settings import get_settings

        provider = await resolve_provider(session, get_settings())
        if provider is not None:
            rows = (await session.execute(select(KbChunk).where(KbChunk.base_id == base.id))).scalars().all()
            if rows:
                vectors = await provider.embed([r.text for r in rows])
                for row, vec in zip(rows, vectors, strict=False):
                    row.embedding = vec
    except Exception as exc:
        log.warning("重建时向量生成失败（全文检索仍可用）：%s", exc)

    await session.commit()
    log.info("知识库 %s 重建完成：%d 篇文档 → %d 片", base.name, len(docs), total_chunks)
    return {
        "docs": len(docs),
        "chunks": total_chunks,
        "chunk_size": base.chunk_size,
        "chunk_overlap": base.chunk_overlap,
    }
