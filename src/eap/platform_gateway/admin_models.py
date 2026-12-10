"""模型设置：厂商与 API Key 的界面化管理。

安全约定（必须遵守）：
  * API Key 只进不出：写入时加密落库，任何响应只回 ``sk-...a1b2`` 提示；
  * 所有写操作要求 ``admin:model:write``，读要求 ``admin:model:read``；
  * 每次写操作后让模型目录缓存失效，下一个请求自动重建——**不需要重启服务**。

优先级：数据库有启用的厂商+模型时用数据库的；否则回退 .env 静态配置。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from eap.chat.registry import invalidate_registry
from eap.db import get_session
from eap.db.models import ModelEntry, ModelVendor
from eap.errors import Conflict, InvalidRequest, NotFound, UpstreamError
from eap.security import Identity
from eap.security.rbac import require_permission
from eap.security.secrets import SecretBox, key_hint, normalize_secret
from eap.settings import Settings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/admin", tags=["model-settings"])

READ = "admin:model:read"
WRITE = "admin:model:write"


# ---------------- 入参 ----------------
class VendorIn(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,31}$", description="厂商标识，模型引用它")
    base_url: str = Field(min_length=8, max_length=512)
    api_key: str = Field(default="", max_length=512)
    timeout_s: int = Field(default=120, ge=5, le=600)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class VendorPatch(BaseModel):
    base_url: str | None = Field(default=None, min_length=8, max_length=512)
    api_key: str | None = Field(default=None, max_length=512, description="留空/不传=保持原 key")
    timeout_s: int | None = Field(default=None, ge=5, le=600)
    extra_headers: dict[str, str] | None = None
    enabled: bool | None = None


class ModelIn(BaseModel):
    id: str = Field(min_length=1, max_length=96)
    vendor_id: str = Field(min_length=1, max_length=64)
    model_name: str = Field(min_length=1, max_length=96)
    label: str = Field(default="", max_length=96)
    aliases: list[str] = Field(default_factory=list)
    reasoning: bool = False
    enabled: bool = True
    sort_order: int = 0


class ModelPatch(BaseModel):
    model_name: str | None = Field(default=None, min_length=1, max_length=96)
    label: str | None = Field(default=None, max_length=96)
    aliases: list[str] | None = None
    reasoning: bool | None = None
    enabled: bool | None = None
    published: bool | None = None
    sort_order: int | None = None


# ---------------- 工具 ----------------
def _box(request: Request) -> SecretBox:
    settings: Settings = request.app.state.settings
    secret = settings.security.secret_key.get_secret_value()
    if not secret:
        raise InvalidRequest(
            "未配置 EAP_SECURITY__SECRET_KEY，无法保存 API Key",
            details={"hint": "在 .env 里设置一个 32 位以上的随机串"},
        )
    return SecretBox(secret)


def _vendor_dict(v: ModelVendor) -> dict[str, Any]:
    return {
        "id": v.id,
        "name": v.name,
        "base_url": v.base_url,
        "api_key_hint": v.api_key_hint,  # 只回提示，永不回明文
        "has_key": bool(v.api_key_ct),
        "enabled": v.enabled,
        "timeout_s": v.timeout_s,
        "extra_headers": v.extra_headers or {},
        "updated_at": v.updated_at.isoformat() if v.updated_at else None,
    }


def _model_dict(m: ModelEntry, vendor_name: str = "") -> dict[str, Any]:
    return {
        "id": m.id,
        "vendor_id": m.vendor_id,
        "vendor": vendor_name,
        "model_name": m.model_name,
        "label": m.label or m.id,
        "aliases": m.aliases or [],
        "reasoning": m.reasoning,
        "enabled": m.enabled,
        "published": m.published,
        "sort_order": m.sort_order,
        "is_default": m.is_default,
    }


async def _check_alias_conflict(s: AsyncSession, aliases: list[str], model_id: str) -> None:
    """别名必须全局唯一，否则前端传别名时不知道该解析成哪个模型。"""
    if not aliases:
        return
    rows = (await s.execute(select(ModelEntry).where(ModelEntry.id != model_id))).scalars().all()
    taken: dict[str, str] = {}
    for r in rows:
        for a in r.aliases or []:
            taken[a] = r.id
    clash = [a for a in aliases if a in taken]
    if clash:
        raise Conflict(f"别名已被占用: {', '.join(f'{a}({taken[a]})' for a in clash)}")


# ---------------- 厂商 ----------------
@router.get("/model-vendors")
async def list_vendors(
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(READ)),
) -> dict:
    rows = (await session.execute(select(ModelVendor).order_by(ModelVendor.name))).scalars().all()
    return {"count": len(rows), "items": [_vendor_dict(v) for v in rows]}


@router.post("/model-vendors")
async def create_vendor(
    body: VendorIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(WRITE)),
) -> dict:
    exists = (await session.execute(select(ModelVendor).where(ModelVendor.name == body.name))).scalar_one_or_none()
    if exists is not None:
        raise Conflict(f"厂商标识已存在: {body.name}")
    if not body.base_url.startswith(("http://", "https://")):
        raise InvalidRequest("base_url 必须以 http(s):// 开头")

    box = _box(request) if body.api_key else None
    v = ModelVendor(
        id=f"mv_{uuid.uuid4().hex[:16]}",
        name=body.name,
        base_url=body.base_url.rstrip("/"),
        api_key_ct=box.encrypt(normalize_secret(body.api_key)) if box else "",
        api_key_hint=key_hint(body.api_key),
        timeout_s=body.timeout_s,
        extra_headers=body.extra_headers,
        enabled=body.enabled,
    )
    session.add(v)
    await session.flush()
    invalidate_registry(request)
    log.info("新增模型厂商 name=%s by=%s", body.name, actor.user_id)
    return _vendor_dict(v)


@router.patch("/model-vendors/{vendor_id}")
async def update_vendor(
    vendor_id: str,
    body: VendorPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(WRITE)),
) -> dict:
    v = await session.get(ModelVendor, vendor_id)
    if v is None:
        raise NotFound(f"厂商不存在: {vendor_id}")
    if body.base_url is not None:
        if not body.base_url.startswith(("http://", "https://")):
            raise InvalidRequest("base_url 必须以 http(s):// 开头")
        v.base_url = body.base_url.rstrip("/")
    if body.api_key:  # 只有显式传了新 key 才覆盖，空串=保持不变
        box = _box(request)
        v.api_key_ct = box.encrypt(normalize_secret(body.api_key))
        v.api_key_hint = key_hint(body.api_key)
    if body.timeout_s is not None:
        v.timeout_s = body.timeout_s
    if body.extra_headers is not None:
        v.extra_headers = body.extra_headers
    if body.enabled is not None:
        v.enabled = body.enabled
    invalidate_registry(request)
    return _vendor_dict(v)


@router.delete("/model-vendors/{vendor_id}")
async def delete_vendor(
    vendor_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(WRITE)),
) -> dict:
    v = await session.get(ModelVendor, vendor_id)
    if v is None:
        raise NotFound(f"厂商不存在: {vendor_id}")
    await session.delete(v)  # 级联删除其下模型（ondelete=CASCADE）
    invalidate_registry(request)
    return {"ok": True}


@router.post("/model-vendors/{vendor_id}/test")
async def test_vendor(
    vendor_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(WRITE)),
) -> dict:
    """真连一次厂商：用该厂商下第一个启用模型发一条 1 token 的请求。

    只返回成功/失败与状态码，不回显 key。
    """
    v = await session.get(ModelVendor, vendor_id)
    if v is None:
        raise NotFound(f"厂商不存在: {vendor_id}")
    if not v.api_key_ct:
        raise InvalidRequest("该厂商还没配置 API Key")
    entry = (
        await session.execute(
            select(ModelEntry).where(ModelEntry.vendor_id == v.id, ModelEntry.enabled.is_(True)).limit(1)
        )
    ).scalar_one_or_none()
    if entry is None:
        raise InvalidRequest("该厂商下没有启用的模型，无法测试")

    api_key = _box(request).decrypt(v.api_key_ct)
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    headers.update(v.extra_headers or {})
    payload = {
        "model": entry.model_name,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=min(v.timeout_s, 30)) as http:
            r = await http.post(f"{v.base_url.rstrip('/')}/chat/completions", json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"连接失败: {type(exc).__name__}") from exc

    ok = r.status_code < 400
    return {
        "ok": ok,
        "status": r.status_code,
        "model": entry.model_name,
        "detail": "连接正常" if ok else (r.text or "")[:300],
    }


# ---------------- 模型目录 ----------------
@router.get("/models")
async def list_models_admin(
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(READ)),
) -> dict:
    vendors = {v.id: v.name for v in (await session.execute(select(ModelVendor))).scalars().all()}
    rows = (await session.execute(select(ModelEntry).order_by(ModelEntry.sort_order, ModelEntry.id))).scalars().all()
    return {"count": len(rows), "items": [_model_dict(m, vendors.get(m.vendor_id, "?")) for m in rows]}


@router.post("/models")
async def create_model(
    body: ModelIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(WRITE)),
) -> dict:
    vendor = await session.get(ModelVendor, body.vendor_id)
    if vendor is None:
        raise NotFound(f"厂商不存在: {body.vendor_id}")
    if await session.get(ModelEntry, body.id) is not None:
        raise Conflict(f"模型标识已存在: {body.id}")
    await _check_alias_conflict(session, body.aliases, body.id)

    m = ModelEntry(
        id=body.id,
        vendor_id=body.vendor_id,
        model_name=body.model_name,
        label=body.label,
        aliases=body.aliases,
        reasoning=body.reasoning,
        enabled=body.enabled,
        sort_order=body.sort_order,
    )
    session.add(m)
    await session.flush()
    invalidate_registry(request)
    return _model_dict(m, vendor.name)


@router.patch("/models/{model_id}")
async def update_model(
    model_id: str,
    body: ModelPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(WRITE)),
) -> dict:
    m = await session.get(ModelEntry, model_id)
    if m is None:
        raise NotFound(f"模型不存在: {model_id}")
    if body.aliases is not None:
        await _check_alias_conflict(session, body.aliases, model_id)
        m.aliases = body.aliases
    for field in ("model_name", "label", "aliases", "reasoning", "enabled", "published", "sort_order"):
        val = getattr(body, field)
        if val is not None:
            setattr(m, field, val)
    invalidate_registry(request)
    vendor = await session.get(ModelVendor, m.vendor_id)
    return _model_dict(m, vendor.name if vendor else "")


@router.post("/models/{model_id}/default")
async def set_default_model(
    model_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(WRITE)),
) -> dict:
    """把某个模型设为新会话的默认选中项。

    全表只有一条 is_default=true：用**单条 UPDATE** 同时清旧的、置新的，
    避免"先清后置"两条语句在并发下出现两个默认项。
    """
    m = await session.get(ModelEntry, model_id)
    if m is None:
        raise NotFound(f"模型不存在: {model_id}")
    if not m.enabled:
        raise InvalidRequest("停用的模型不能设为默认，请先启用")

    await session.execute(update(ModelEntry).values(is_default=(ModelEntry.id == model_id)))
    invalidate_registry(request)
    log.info("默认模型设为 %s by=%s", model_id, actor.user_id)
    return {"ok": True, "default": model_id}


@router.delete("/models/{model_id}")
async def delete_model(
    model_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission(WRITE)),
) -> dict:
    m = await session.get(ModelEntry, model_id)
    if m is None:
        raise NotFound(f"模型不存在: {model_id}")
    was_default = m.is_default
    await session.delete(m)
    await session.flush()
    if was_default:
        nxt = (
            await session.execute(
                select(ModelEntry)
                .where(ModelEntry.enabled.is_(True))
                .order_by(ModelEntry.sort_order, ModelEntry.id)
                .limit(1)
            )
        ).scalar_one_or_none()
        if nxt is not None:
            nxt.is_default = True
            log.info("默认模型被删除，顺延为 %s", nxt.id)
    invalidate_registry(request)
    return {"ok": True}
