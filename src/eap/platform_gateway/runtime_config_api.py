"""运行时参数接口：并发上限、熔断阈值、重试、降级模型。

为什么参数要放界面：
  这些值往往在"出事那一刻"才需要调（上游抖动、供应商限流）。
  要求值班同学登服务器改 .env 再重启，等于让事故多持续十分钟。
  改完 5 秒内生效，是这套东西有意义的前提。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from eap.chat.registry import get_registry
from eap.db import get_session
from eap.resilience import get_guard, get_store
from eap.security.deps import Identity
from eap.security.rbac import require_permission

router = APIRouter(prefix="/v1/admin/runtime-config", tags=["runtime-config"])

WRITE = "admin:model:write"

SessionDep = Depends(get_session)
AdminRead = Depends(require_permission("admin:model:read"))
AdminWrite = Depends(require_permission(WRITE))


class ResilienceIn(BaseModel):
    """界面上的七个参数。上下限都是经验值：

    * 并发 <1 等于禁用；>64 会把上游限流打爆
    * 熔断阈值 <2 会因偶发超时频繁误熔断
    """

    concurrency_per_vendor: int = Field(8, ge=1, le=64, description="每个厂商同时在飞的请求上限")
    queue_timeout_s: float = Field(30, ge=1, le=300, description="排队超过多少秒直接失败")
    breaker_fail_threshold: int = Field(5, ge=2, le=50, description="连续失败多少次触发熔断")
    breaker_cooldown_s: float = Field(30, ge=5, le=600, description="熔断后多久再放一个请求试探")
    retry_max: int = Field(2, ge=0, le=5, description="上游抖动的重试次数（只对幂等调用）")
    retry_base_ms: int = Field(400, ge=100, le=5000, description="重试基础间隔，指数退避 + 抖动")
    fallback_model: str = Field("", description="兼容旧配置的单级降级目标；链非空时以链为准")
    # 新增字段默认 None：老客户端只发原有七项时，不会把库里的降级链清空
    fallback_chain: list[str] | None = Field(
        None, description="对话类请求的降级链（按序尝试，目录 id）"
    )
    fallback_chain_tools: list[str] | None = Field(
        None, description="工具调用型请求的降级链；留空=按能力过滤后复用主链"
    )
    fallback_deadline_s: float | None = Field(None, ge=0, le=600, description="整条链共享的 deadline（秒）")
    sticky_ttl_s: float | None = Field(None, ge=0, le=86400, description="会话粘性 TTL（秒），0=不粘")


@router.get("")
async def read_config(actor: Identity = Depends(require_permission(WRITE))) -> dict[str, Any]:
    cfg = await get_store().refresh(force=True)
    return {
        "config": cfg.__dict__,
        "vendors": get_guard().snapshot(),
        "note": "改动 5 秒内对全部入口生效，无需重启",
    }


@router.put("")
async def update_config(
    body: ResilienceIn,
    request: Request,
    actor: Identity = Depends(require_permission(WRITE)),
) -> dict[str, Any]:
    """保存并让降级链**立即校验**。

    为什么必须在保存时校验：降级链里写错一个模型名，
    平时完全没感觉，直到主厂商挂了那一刻才发现"降级目标不存在"——
    那时候现场已经没有时间改配置了。
    """
    values = body.model_dump(exclude_none=True)
    chain_fields = ("fallback_chain", "fallback_chain_tools")
    if any(values.get(f) for f in chain_fields):
        registry = await get_registry(request)
        for field in chain_fields:
            ids = values.get(field) or []
            unknown = [i for i in ids if not registry.is_known(str(i))]
            if unknown:
                raise HTTPException(
                    status_code=422,
                    detail=f"{field} 中的模型不在目录里：{unknown}；"
                    f"可选：{[str(s.get('id')) for s in registry.catalog()]}",
                )
    cfg = await get_store().save(values, actor=getattr(actor, "user_id", ""))
    return {"ok": True, "config": cfg.__dict__, "note": "已生效（下一次调用即使用新参数）"}

# ---------------------------------------------------------------- 向量检索（embedding）


class EmbeddingIn(BaseModel):
    model_config = {"extra": "forbid"}

    enabled: bool | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = Field(None, description="留空=保持不变；传空串=清除；传值=加密覆盖")
    dim: int | None = None
    weight: float | None = Field(None, ge=0.0, le=1.0)
    vendor_id: str | None = None


def _emb_payload(rt: Any) -> dict[str, Any]:
    from eap.kb.embedding import mask_key

    return {
        "enabled": rt.enabled,
        "base_url": rt.base_url,
        "model": rt.model,
        "dim": rt.dim,
        "weight": rt.weight,
        "vendor_id": rt.vendor_id,
        "api_key_masked": mask_key(rt),
        "has_key": bool(rt.api_key),
        "ready": rt.ready,
    }


@router.get("/embedding")
async def get_embedding(
    identity: Identity = AdminRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """向量检索配置：key 只回末 4 位。"""
    from eap.kb.embedding import load_runtime
    from eap.settings import get_settings

    rt = await load_runtime(session, get_settings(), force=True)
    return {"ok": True, **_emb_payload(rt)}


@router.put("/embedding")
async def put_embedding(
    body: EmbeddingIn,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """保存并立即生效（下一次检索就会用到新配置，无需重启）。"""
    from eap.kb.embedding import save_runtime
    from eap.settings import get_settings

    values = body.model_dump(exclude_none=True)
    rt = await save_runtime(session, get_settings(), values, actor=identity.user_id)
    return {"ok": True, **_emb_payload(rt)}


@router.post("/embedding/test")
async def test_embedding(
    identity: Identity = AdminRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """拿当前保存的配置真调一次 /embeddings，告诉你通不通、多少维。

    为什么必须有这个按钮：向量检索失败是"静默降级"的，
    不探测就只能靠"搜出来感觉不对"来发现，太晚了。
    """
    from eap.kb.embedding import resolve_provider
    from eap.settings import get_settings

    settings = get_settings()
    provider = await resolve_provider(session, settings)
    if provider is None:
        return {"ok": False, "error": "配置不完整（需要 base_url + model，以及 api_key 或 vendor_id）"}
    try:
        vectors = await provider.embed(["退货时限是 7 日"])
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    dim = len(vectors[0]) if vectors else 0
    return {"ok": True, "dim": dim, "model": provider.model, "base_url": provider.base_url}

# ---------------------------------------------------------------- 向量库（vector 模式用）


class VectorStoreIn(BaseModel):
    model_config = {"extra": "forbid"}

    enabled: bool | None = None
    base_url: str | None = None
    collection: str | None = None
    dim: int | None = Field(None, ge=1, le=8192)
    api_key: str | None = None


def _vs_payload(cfg: Any) -> dict[str, Any]:
    key = getattr(cfg, "api_key", "") or ""
    return {
        "enabled": getattr(cfg, "enabled", False),
        "base_url": getattr(cfg, "base_url", ""),
        "collection": getattr(cfg, "collection", "eap_kb"),
        "dim": getattr(cfg, "dim", 1024),
        "api_key_masked": f"****{key[-4:]}" if len(key) > 4 else ("已配置" if key else ""),
        "has_key": bool(key),
    }


@router.get("/vector-store")
async def get_vector_store(
    identity: Identity = AdminRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    from eap.kb.vector_store import VectorStoreConfig, resolve_store
    from eap.settings import get_settings

    store = await resolve_store(session, get_settings(), force=True)
    if store is None:
        from sqlalchemy import select

        from eap.db.models import RuntimeConfig

        rows = (await session.execute(select(RuntimeConfig).where(RuntimeConfig.key == "vector_store"))).scalars().all()
        cfg = dict(rows[0].value) if rows and rows[0].value else {}
        return {
            "ok": True,
            **_vs_payload(VectorStoreConfig(enabled=bool(cfg.get("enabled")), base_url=cfg.get("base_url", ""))),
        }
    return {"ok": True, **_vs_payload(store.cfg)}


@router.put("/vector-store")
async def put_vector_store(
    body: VectorStoreIn,
    identity: Identity = AdminWrite,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    from eap.kb.vector_store import resolve_store, save_store
    from eap.settings import get_settings

    settings = get_settings()
    await save_store(session, settings, body.model_dump(exclude_none=True), actor=identity.user_id)
    store = await resolve_store(session, settings, force=True)
    if store is None:
        return {"ok": True, "ready": False, "note": "已保存；未填 base_url 或未启用，vector 模式将不可用"}
    return {"ok": True, "ready": True, **_vs_payload(store.cfg)}


@router.post("/vector-store/test")
async def test_vector_store(
    identity: Identity = AdminRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """探一次向量库：能建/能读集合就算通。"""
    from eap.kb.vector_store import VectorStoreUnavailable, resolve_store
    from eap.settings import get_settings

    store = await resolve_store(session, get_settings(), force=True)
    if store is None:
        return {"ok": False, "error": "未配置向量库（需要 base_url，并启用）"}
    try:
        await store.ensure_collection()
    except VectorStoreUnavailable as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    return {"ok": True, "collection": store.cfg.collection, "dim": store.cfg.dim, "base_url": store.cfg.base_url}

