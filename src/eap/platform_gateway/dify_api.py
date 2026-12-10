"""Dify 应用目录接口。

三组：
  * `/v1/admin/dify/sync`    同步目录（管理员点一次，Dify 加了工作流这边就多一个工具）
  * `/v1/admin/dify/apps`    目录维护（补 App Key、启停、改工具名）
  * `/v1/internal/dify/apps` 给适配器取快照（共享令牌，不走用户 JWT）
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import DifyApp
from eap.dify_catalog import enabled_apps, sync_catalog
from eap.errors import Forbidden, NotFound
from eap.security.rbac import require_permission
from eap.security.secrets import SecretBox
from eap.settings import get_settings

router = APIRouter(tags=["dify-catalog"])


def _box() -> SecretBox:
    return SecretBox(get_settings().security.secret_key.get_secret_value())


def _mask(enc: str) -> str:
    """只回末 4 位：App Key 泄漏等于别人能直接跑你的工作流。"""
    if not enc:
        return ""
    try:
        plain = _box().decrypt(enc)
        return f"***{plain[-4:]}" if len(plain) > 8 else "***"
    except Exception:
        return "***（无法解密）"


def _public(row: DifyApp) -> dict[str, Any]:
    return {
        "id": row.id,
        "app_id": row.app_id,
        "name": row.name,
        "mode": row.mode,
        "tool_name": row.tool_name,
        "enabled": row.enabled,
        "has_key": bool(row.api_key_enc),
        "api_key_masked": _mask(row.api_key_enc),
        "input_schema": row.input_schema or {},
        "last_sync_at": row.last_sync_at.isoformat() if row.last_sync_at else "",
        "sync_error": row.sync_error,
    }


@router.get("/v1/admin/dify/apps")
async def list_apps(
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:read")),
) -> dict:
    rows = (await session.execute(select(DifyApp).order_by(DifyApp.name))).scalars().all()
    return {"count": len(rows), "items": [_public(r) for r in rows]}


@router.post("/v1/admin/dify/sync")
async def sync(
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:write")),
) -> dict:
    settings = get_settings()
    return await sync_catalog(
        session,
        settings.dify,
        box=_box(),
        default_key=settings.dify.api_key.get_secret_value(),
    )


class AppPatch(BaseModel):
    api_key: str | None = Field(default=None, description="Dify App Key（只写不读）")
    enabled: bool | None = None
    tool_name: str | None = Field(default=None, max_length=64)


@router.put("/v1/admin/dify/apps/{app_id}")
async def patch_app(
    app_id: str,
    body: AppPatch,
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:write")),
) -> dict:
    row = (await session.execute(select(DifyApp).where(DifyApp.app_id == app_id))).scalar_one_or_none()
    if row is None:
        raise NotFound(f"目录里没有应用 {app_id}（先同步一次）")

    if body.api_key is not None:
        key = body.api_key.strip()
        # 用户常见错误：把整串 "Bearer xxx" 粘进来
        if key.lower().startswith("bearer "):
            key = key[7:].strip()
        row.api_key_enc = _box().encrypt(key) if key else ""
        row.sync_error = "" if key else row.sync_error

    if body.enabled is not None:
        row.enabled = body.enabled

    if body.tool_name is not None:
        name = body.tool_name.strip()
        if not name.startswith("dify."):
            name = f"dify.{name}"
        # 工具名必须全局唯一，否则"调 A 却打到 B"
        dup = (
            await session.execute(select(DifyApp).where(DifyApp.tool_name == name, DifyApp.app_id != app_id))
        ).scalar_one_or_none()
        if dup is not None:
            raise Forbidden(f"工具名 {name} 已被应用「{dup.name}」占用")
        row.tool_name = name

    await session.commit()
    return _public(row)


@router.post("/v1/admin/dify/apps/{app_id}/schema")
async def refresh_schema(
    app_id: str,
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:write")),
) -> dict:
    """补了 Key 之后重新取一次入参 schema（否则工具描述里没有参数）。"""
    from eap.dify_catalog import _fetch_parameters, schema_from_parameters

    row = (await session.execute(select(DifyApp).where(DifyApp.app_id == app_id))).scalar_one_or_none()
    if row is None or not row.api_key_enc:
        raise NotFound("应用不存在或还没配 App Key")

    settings = get_settings()
    params = await _fetch_parameters(settings.dify.api_base, _box().decrypt(row.api_key_enc))
    row.input_schema = schema_from_parameters(params)
    row.sync_error = ""
    await session.commit()
    return {"app_id": app_id, "input_schema": row.input_schema}


@router.get("/v1/internal/dify/apps")
async def internal_apps(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """适配器取目录快照。

    为什么不用用户 JWT：适配器是服务身份，没有用户上下文；
    这里用共享令牌（`EAP_DIFY__CATALOG_TOKEN`），未配置时只允许回环地址。
    """
    settings = get_settings()
    expected = settings.dify.catalog_token
    if expected:
        if request.headers.get("x-eap-catalog-token", "") != expected:
            raise Forbidden("目录令牌不正确")
    else:
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost"):
            raise Forbidden("未配置目录令牌时只允许本机访问")

    return {"items": await enabled_apps(session, _box())}


@router.post("/v1/admin/dify/apps/{app_id}/enable")
async def toggle(
    app_id: str,
    enabled: bool = True,
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:write")),
) -> dict:
    row = (await session.execute(select(DifyApp).where(DifyApp.app_id == app_id))).scalar_one_or_none()
    if row is None:
        raise NotFound(app_id)
    row.enabled = enabled
    await session.commit()
    return _public(row)


_ = uuid  # 保留导入以便后续批量操作使用
