"""虚拟 API Key 的生成、哈希与校验。

安全约定（不要改）：
  * 明文 ``sk-eap-xxxx`` 只在创建响应里出现一次，库里只存 sha256
  * 校验用 ``hmac.compare_digest``，避免时序侧信道
  * 吊销即时生效：每次请求都查库，不做本地缓存（企业规模下这点开销可忽略）
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.base import ensure_utc
from eap.db.models import ApiKey, User
from eap.errors import Unauthenticated

KEY_PREFIX = "sk-eap-"
_SECRET_LEN = 32
# 前缀长度：含 KEY_PREFIX 在内共 15 字符（sk-eap- + 8），足够定位且不泄露密钥
_PREFIX_LEN = len(KEY_PREFIX) + 8


def hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def new_key() -> tuple[str, str, str]:
    """生成 (明文, 前缀, 哈希)。明文只应由调用方返回给用户一次。"""
    secret = secrets.token_urlsafe(_SECRET_LEN).replace("-", "").replace("_", "")[:_SECRET_LEN].ljust(_SECRET_LEN, "x")
    plaintext = f"{KEY_PREFIX}{secret}"
    return plaintext, plaintext[:_PREFIX_LEN], hash_key(plaintext)


@dataclass(frozen=True, slots=True)
class KeyIdentity:
    """由 API key 解析出的调用身份。"""

    key_id: str
    user_id: str
    prefix: str
    name: str = ""
    # 归属应用：None/"" 表示个人工具 key（未归因到具体系统）
    app_id: str = ""
    allowed_models: tuple[str, ...] = ()
    is_superuser: bool = False
    extra: dict = field(default_factory=dict)


def _strip_bearer(authorization: str) -> str:
    """剥掉（可能重复的）Bearer 前缀。

    用户经常把整串 "Bearer sk-eap-..." 粘进"token"字段，客户端又加一个前缀，
    结果服务器收到 "Bearer Bearer sk-eap-..."。宽容掉这层，比让用户自己猜好。
    """
    value = (authorization or "").strip()
    for _ in range(3):
        if value.lower().startswith("bearer "):
            value = value[7:].strip()
        else:
            break
    return value


def looks_like_api_key(authorization: str) -> bool:
    return _strip_bearer(authorization).startswith(KEY_PREFIX)


async def resolve_key(session: AsyncSession, authorization: str) -> KeyIdentity:
    """把 Authorization 头解析成 KeyIdentity；任何异常都抛 401，不泄露细节。"""
    plaintext = _strip_bearer(authorization)
    if not plaintext.startswith(KEY_PREFIX):
        raise Unauthenticated("缺少或非法的 API Key")
    if len(plaintext) < len(KEY_PREFIX) + 8:
        raise Unauthenticated("API Key 格式不正确")

    prefix = plaintext[:_PREFIX_LEN]
    row = (await session.execute(select(ApiKey).where(ApiKey.prefix == prefix))).scalar_one_or_none()
    if row is None or not hmac.compare_digest(row.key_hash, hash_key(plaintext)):
        raise Unauthenticated("API Key 无效")
    if row.status != "active":
        raise Unauthenticated("API Key 已吊销")
    expires_at = ensure_utc(row.expires_at)
    if expires_at is not None and expires_at <= datetime.now(UTC):
        raise Unauthenticated("API Key 已过期")

    user = await session.get(User, row.user_id)
    if user is None or user.status != "active":
        raise Unauthenticated("API Key 的归属人已停用")

    row.last_used_at = datetime.now(UTC)
    return KeyIdentity(
        key_id=row.id,
        user_id=row.user_id,
        prefix=row.prefix,
        name=row.name or "",
        app_id=row.app_id or "",
        allowed_models=tuple(row.allowed_models or ()),
        is_superuser=bool(user.is_superuser),
    )
