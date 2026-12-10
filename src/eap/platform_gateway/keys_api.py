"""API Key 管理：签发 / 查看 / 吊销。

规则：
  * 明文只在签发响应里出现一次（``key`` 字段），之后任何接口都只回前缀
  * 员工只能看到并吊销自己的 key；管理员可看全部（``/v1/admin/keys``）
  * 吊销即时生效 —— 鉴权每次查库
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import ApiKey, User
from eap.errors import Forbidden, InvalidRequest, NotFound
from eap.security import Identity, get_identity
from eap.security.api_keys import new_key
from eap.security.rbac import require_permission

log = logging.getLogger(__name__)
router = APIRouter(tags=["keys"])


class KeyIn(BaseModel):
    name: str = Field(default="", max_length=64, description="备注名，如 我的笔记本-Cursor")
    allowed_models: list[str] = Field(default_factory=list, description="允许的模型 id；留空=按订阅范围")
    expires_in_days: int = Field(default=0, ge=0, le=3650, description="有效期天数，0 表示长期")
    app_id: str = Field("", max_length=64, description="归属应用 id；留空=个人工具 key（未归因）")


def _key_dict(k: ApiKey) -> dict:
    return {
        "id": k.id,
        "name": k.name,
        "prefix": k.prefix,
        "status": k.status,
        "app_id": k.app_id,
        "allowed_models": k.allowed_models or [],
        "created_at": k.created_at.isoformat() if k.created_at else None,
        "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
        "expires_at": k.expires_at.isoformat() if k.expires_at else None,
    }


@router.post("/v1/keys")
async def create_key(
    body: KeyIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    plaintext, prefix, digest = new_key()
    expires = datetime.now(UTC) + timedelta(days=body.expires_in_days) if body.expires_in_days else None

    # 归属应用校验：只有**应用负责人**或管理员能签发带 app_id 的 key，
    # 否则任何人都能把账单挂到别人部门头上（成本归因一旦可伪造，账单就没有意义）。
    app_id = body.app_id or None
    if app_id:
        from eap.db.models import App

        app = await session.get(App, app_id)
        if app is None:
            raise InvalidRequest("应用不存在")
        if app.status != "active":
            raise InvalidRequest("应用已停用，不能签发新 key")
        owner = await session.get(User, identity.user_id)
        if app.owner_user_id != identity.user_id and not (owner and owner.is_superuser):
            raise Forbidden("只有应用负责人可以为其签发 key")

    row = ApiKey(
        id=uuid.uuid4().hex,
        user_id=identity.user_id,
        name=body.name,
        prefix=prefix,
        key_hash=digest,
        app_id=app_id,
        allowed_models=body.allowed_models,
        expires_at=expires,
    )
    session.add(row)
    await session.commit()  # 响应返回前落库：避免"刚建的 key 立即可用"的竞态
    log.info("签发 API Key user=%s prefix=%s", identity.user_id, prefix)
    return {
        "ok": True,
        # ⚠️ 明文仅此一次
        "key": plaintext,
        "item": _key_dict(row),
        "notice": "这是唯一一次显示完整密钥，请立即保存；之后只能看到前缀。",
    }


@router.get("/v1/keys")
async def list_my_keys(
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    rows = (
        (
            await session.execute(
                select(ApiKey).where(ApiKey.user_id == identity.user_id).order_by(ApiKey.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return {"count": len(rows), "items": [_key_dict(k) for k in rows]}


@router.delete("/v1/keys/{key_id}")
async def revoke_key(
    key_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    row = await session.get(ApiKey, key_id)
    if row is None:
        raise NotFound("key 不存在")
    if row.user_id != identity.user_id and not identity.dev_mode:
        raise Forbidden("只能吊销自己的 key")
    if row.status == "revoked":
        return {"ok": True, "status": "revoked"}
    row.status = "revoked"
    row.revoked_at = datetime.now(UTC)
    row.revoked_by = identity.user_id
    await session.commit()  # 吊销必须"立刻"生效，不能等 teardown
    log.info("吊销 API Key by=%s key=%s", identity.user_id, key_id)
    return {"ok": True, "status": "revoked"}


@router.get("/v1/admin/keys")
async def list_all_keys(
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:user:read")),
) -> dict:
    rows = (await session.execute(select(ApiKey).order_by(ApiKey.created_at.desc()).limit(500))).scalars().all()
    return {
        "count": len(rows),
        "items": [{**_key_dict(k), "user_id": k.user_id} for k in rows],
    }
