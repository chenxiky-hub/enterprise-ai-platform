"""知识库接口：库管理、文档入库、检索。

权限口径（刻意保守）：
  * 管理动作（建库/传文档/删）→ ``admin:kb:write``
  * 检索 → 任何登录用户，但只看得到自己能看的库：
      - visibility=private  → 只有创建者
      - data_domain 非空    → 暂只对管理员开放（部门数据域映射还没接）
      - 其余 org 库         → 所有登录用户
  宁可先严后松：知识库最容易出的问题不是"搜不到"，而是"搜到了不该看的"。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import KbBase, KbChunk, KbDoc
from eap.kb import service as kb
from eap.security.deps import Identity
from eap.security.rbac import require_permission

router = APIRouter(prefix="/v1", tags=["knowledge"])

WRITE = "admin:kb:write"
READ = "admin:kb:read"

SessionDep = Depends(get_session)
AdminWrite = Depends(require_permission(WRITE))
AdminRead = Depends(require_permission(READ))
UserRead = Depends(require_permission("kb:read"))


class BaseIn(BaseModel):
    name: str = Field(min_length=1, max_length=96)
    description: str = Field("", max_length=500)
    data_domain: str = Field("", max_length=64, description="数据域；空=全局可见（部门映射接入前建议留空）")
    visibility: str = Field("org", pattern="^(org|private)$")
    retrieval_mode: str = Field(
        "fulltext",
        pattern="^(fulltext|hybrid|vector)$",
        description="fulltext=仅全文(零 token，测试用) / hybrid=全文+向量(存 MySQL) / vector=外部向量库",
    )
    chunk_size: int = Field(700, ge=200, le=2000)
    chunk_overlap: int = Field(100, ge=0, le=500)


class BasePatch(BaseModel):
    """部分更新。

    extra="forbid"：字段名写错必须报 422，而不是"静默忽略"——
    之前 chunk_size 不在这里，前端传了却没生效，用户看到"改了切片参数没变化"，
    排查很久才发现是服务端把这个字段丢了。
    """

    model_config = {"extra": "forbid"}

    name: str | None = Field(None, min_length=1, max_length=96)
    description: str | None = Field(None, max_length=500)
    data_domain: str | None = None
    visibility: str | None = Field(None, pattern="^(org|private)$")
    retrieval_mode: str | None = Field(None, pattern="^(fulltext|hybrid|vector)$")
    chunk_size: int | None = Field(None, ge=200, le=2000)
    chunk_overlap: int | None = Field(None, ge=0, le=500)
    enabled: bool | None = None


class DocIn(BaseModel):
    title: str = Field("", max_length=200)
    content: str = Field(min_length=1, max_length=2_000_000)
    source: str = Field("paste", pattern="^(paste|upload|url)$")


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    base_ids: list[str] = Field(default_factory=list, description="留空=所有可见库")
    top_k: int = Field(5, ge=1, le=20)


def _is_admin(identity: Identity) -> bool:
    perms = getattr(identity, "permissions", None) or []
    return "*" in perms or "admin:*" in perms


async def _visible_base_ids(session: AsyncSession, identity: Identity) -> list[str]:
    rows = (await session.execute(select(KbBase))).scalars().all()
    allow: list[str] = []
    for b in rows:
        if not b.enabled:
            continue
        if b.visibility == "private" and b.owner_user_id != identity.user_id and not _is_admin(identity):
            continue
        # TODO(下一步)：接入 user_departments → data_domain 映射后放开
        if b.data_domain and not _is_admin(identity):
            continue
        allow.append(b.id)
    return allow


# ---------------------------------------------------------------- 库


@router.get("/admin/kb/bases")
async def list_bases(
    identity: Identity = AdminRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    rows = (await session.execute(select(KbBase).order_by(KbBase.created_at.desc()))).scalars().all()
    items = []
    for b in rows:
        stats = await kb.base_stats(session, b.id)
        items.append(
            {
                "id": b.id,
                "name": b.name,
                "description": b.description,
                "data_domain": b.data_domain,
                "visibility": b.visibility,
                "retrieval_mode": b.retrieval_mode,
                "chunk_size": b.chunk_size,
                "chunk_overlap": b.chunk_overlap,
                "enabled": b.enabled,
                "owner_user_id": b.owner_user_id,
                **stats,
            }
        )
    return {"count": len(items), "items": items}


@router.post("/admin/kb/bases")
async def create_base(
    body: BaseIn,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    dup = (await session.execute(select(KbBase).where(KbBase.name == body.name))).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=409, detail=f"知识库名已存在：{body.name}")
    row = KbBase(
        id=f"kb_{uuid.uuid4().hex[:16]}",
        name=body.name,
        description=body.description,
        data_domain=body.data_domain,
        visibility=body.visibility,
        retrieval_mode=body.retrieval_mode,
        chunk_size=body.chunk_size,
        chunk_overlap=body.chunk_overlap,
        owner_user_id=identity.user_id,
    )
    session.add(row)
    await session.commit()
    return {"ok": True, "id": row.id}


@router.patch("/admin/kb/bases/{base_id}")
async def patch_base(
    base_id: str,
    body: BasePatch,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    row = await session.get(KbBase, base_id)
    if row is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    changed = body.model_dump(exclude_none=True)
    for field, value in changed.items():
        setattr(row, field, value)
    await session.commit()

    needs_rebuild = any(k in changed for k in ("chunk_size", "chunk_overlap", "retrieval_mode"))
    return {
        "ok": True,
        "needs_rebuild": needs_rebuild,
        "note": "切片参数/检索模式只影响新入库文档；已有文档请点「重建切片」（会按新模式重算向量）"
        if needs_rebuild
        else "",
    }


@router.delete("/admin/kb/bases/{base_id}")
async def delete_base(
    base_id: str,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    row = await session.get(KbBase, base_id)
    if row is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    # 无外键级联：先切片、再文档、最后库（顺序错了会留孤儿）
    await session.execute(delete(KbChunk).where(KbChunk.base_id == base_id))
    await session.execute(delete(KbDoc).where(KbDoc.base_id == base_id))
    await session.execute(delete(KbBase).where(KbBase.id == base_id))
    await session.commit()
    return {"ok": True}


# ---------------------------------------------------------------- 文档


@router.get("/admin/kb/bases/{base_id}/docs")
async def list_docs(
    base_id: str,
    limit: int = Query(100, ge=1, le=500, description="每页条数"),
    offset: int = Query(0, ge=0),
    identity: Identity = AdminRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    # 文档数会随运营增长到上千：必须分页，且 limit 有硬上限，避免一次全表拉取
    total = (
        await session.execute(select(func.count()).select_from(KbDoc).where(KbDoc.base_id == base_id))
    ).scalar_one()
    rows = (
        (
            await session.execute(
                select(KbDoc)
                .where(KbDoc.base_id == base_id)
                .order_by(KbDoc.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return {
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(rows) < int(total),
        "count": len(rows),
        "items": [
            {
                "id": d.id,
                "title": d.title,
                "source": d.source,
                "chars": d.chars,
                "chunk_count": d.chunk_count,
                "status": d.status,
                "restricted_roles": list(d.restricted_roles or []),
                "created_at": d.created_at.isoformat() if d.created_at else "",
            }
            for d in rows
        ],
    }


@router.post("/admin/kb/bases/{base_id}/docs")
async def add_doc(
    base_id: str,
    body: DocIn,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    base = await session.get(KbBase, base_id)
    if base is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    try:
        doc, created = await kb.ingest(
            session, base=base, title=body.title, content=body.content, source=body.source, user_id=identity.user_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "id": doc.id,
        "duplicated": not created,
        "chunks": doc.chunk_count,
        "chars": doc.chars,
        "note": "" if created else "同内容已存在，未重复入库",
    }


@router.delete("/admin/kb/docs/{doc_id}")
async def delete_doc(
    doc_id: str,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    if await session.get(KbDoc, doc_id) is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    await kb.delete_doc(session, doc_id)
    return {"ok": True}


# ---------------------------------------------------------------- 检索


@router.get("/kb/bases")
async def my_bases(
    identity: Identity = UserRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    ids = await _visible_base_ids(session, identity)
    rows = (await session.execute(select(KbBase).where(KbBase.id.in_(ids)))).scalars().all() if ids else []
    return {
        "count": len(rows),
        "items": [{"id": b.id, "name": b.name, "description": b.description} for b in rows],
    }


@router.post("/kb/search")
async def do_search(
    body: SearchIn,
    request: Request,
    identity: Identity = UserRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    allowed = await _visible_base_ids(session, identity)
    if body.base_ids:
        # 显式指定了库就必须在可见范围内取交集；
        # 交集为空时**不能**退化成"所有可见库"——那是 fail-open：
        # 用户以为在查私有库，实际查遍了全公司，越权结果混进答案且无从察觉。
        targets = [b for b in body.base_ids if b in allowed]
        if not targets:
            return {"count": 0, "items": [], "note": "无权访问所请求的知识库"}
    else:
        targets = allowed
        if not targets:
            return {"count": 0, "items": [], "note": "没有可见的知识库"}
    hits = await kb.search(
        session,
        query=body.query,
        base_ids=targets,
        top_k=body.top_k,
        roles=list(identity.roles or []),
        user_id=identity.user_id,
        trace_id=getattr(request.state, "trace_id", ""),
    )
    return {"count": len(hits), "items": [{**h, "citation": kb.cite(h)} for h in hits]}

@router.post("/admin/kb/bases/{base_id}/docs/upload")
async def upload_doc(
    base_id: str,
    file: UploadFile = File(...),
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """上传 PDF / Word / 文本并入库。

    解析失败会返回 400 + 人话原因（加密 PDF、扫描件无文字层、旧版 .doc 等），
    而不是笼统的"上传失败"。
    """
    from eap.kb.extract import ExtractError, extract

    base = await session.get(KbBase, base_id)
    if base is None:
        raise HTTPException(status_code=404, detail="知识库不存在")

    data = await file.read()
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="文件超过 20MB，请拆分后再上传")
    try:
        text, note = extract(file.filename or "upload.txt", data)
    except ExtractError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        doc, created = await kb.ingest(
            session,
            base=base,
            title=(file.filename or "上传文档")[:200],
            content=text,
            source="upload",
            user_id=identity.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "ok": True,
        "id": doc.id,
        "duplicated": not created,
        "chars": doc.chars,
        "chunks": doc.chunk_count,
        "extract_note": note,
    }


@router.post("/admin/kb/bases/{base_id}/rebuild")
async def rebuild_base(
    base_id: str,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """按当前 chunk_size/overlap 重建整个库的切片。

    改了切片参数必须跑一次，否则旧文档还是老切片——
    这是"看起来改了、其实没生效"的典型来源。
    """
    base = await session.get(KbBase, base_id)
    if base is None:
        raise HTTPException(status_code=404, detail="知识库不存在")
    stats = await kb.rebuild_base(session, base)
    return {"ok": True, **stats}


class DocAcl(BaseModel):
    restricted_roles: list[str] = Field(default_factory=list, description="允许访问的角色编码；空=继承知识库")


@router.patch("/admin/kb/docs/{doc_id}/acl")
async def set_doc_acl(
    doc_id: str,
    body: DocAcl,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """文档级可见角色。

    语义：空列表 = 继承知识库可见性；非空 = 只有这些角色能检索到该文档。
    这是"库里有合同、但不是所有人都该看"的场景所需要的那一层。
    """
    doc = await session.get(KbDoc, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    # 归一：允许传角色 id（r_xxx）或编码（platform_admin），一律存编码——
    # 因为登录令牌里的 roles 是编码，存 id 会导致"配了 ACL 但谁都不匹配"
    from sqlalchemy import select as _select

    from eap.db.models import Role as _Role

    raw = [r.strip() for r in body.restricted_roles if r.strip()]
    codes: list[str] = []
    if raw:
        rows = (await session.execute(_select(_Role).where(_Role.id.in_(raw) | _Role.code.in_(raw)))).scalars().all()
        by_id = {r.id: r.code for r in rows}
        codes = [by_id.get(item, item) for item in raw]  # id → code；本来就是 code 的原样保留
    doc.restricted_roles = codes
    await session.commit()
    return {"ok": True, "restricted_roles": doc.restricted_roles}

@router.get("/admin/kb/stats")
async def kb_stats(
    days: int = 7,
    identity: Identity = AdminRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """检索分析：回答"大家在问什么、什么搜不到、命中率在变好还是变坏"。

    为什么这三个数字最重要：
      * 零命中最多的查询 = 该补的文档（或该改的切片参数）
      * 命中率趋势       = 调参/换模型到底有没有用
      * 平均耗时的长尾   = 是不是切片太大或向量库慢
    """
    from datetime import timedelta

    from sqlalchemy import func

    from eap.db.models import KbQuery

    since = datetime.now(UTC) - timedelta(days=max(1, min(days, 90)))
    base_where = KbQuery.created_at >= since

    total = int((await session.execute(select(func.count()).select_from(KbQuery).where(base_where))).scalar() or 0)
    zero = int(
        (
            await session.execute(
                select(func.count()).select_from(KbQuery).where(base_where, KbQuery.hits == 0)
            )
        ).scalar()
        or 0
    )
    avg_ms = float(
        (await session.execute(select(func.avg(KbQuery.latency_ms)).where(base_where))).scalar() or 0
    )
    vec_share = int(
        (
            await session.execute(
                select(func.count()).select_from(KbQuery).where(base_where, KbQuery.vec_used.is_(True))
            )
        ).scalar()
        or 0
    )

    zero_rows = (
        await session.execute(
            select(KbQuery.query, func.count().label("n"))
            .where(base_where, KbQuery.hits == 0)
            .group_by(KbQuery.query)
            .order_by(func.count().desc())
            .limit(10)
        )
    ).all()
    top_rows = (
        await session.execute(
            select(KbQuery.query, func.count().label("n"), func.avg(KbQuery.top_score).label("s"))
            .where(base_where)
            .group_by(KbQuery.query)
            .order_by(func.count().desc())
            .limit(10)
        )
    ).all()

    return {
        "days": days,
        "total": total,
        "zero_hit": zero,
        "hit_rate": round((total - zero) / total, 4) if total else 0.0,
        "avg_latency_ms": round(avg_ms, 1),
        "vec_used_ratio": round(vec_share / total, 4) if total else 0.0,
        "top_queries": [{"query": q, "count": int(n), "avg_score": round(float(s or 0), 3)} for q, n, s in top_rows],
        "zero_hit_queries": [{"query": q, "count": int(n)} for q, n in zero_rows],
    }

