"""令牌签发与验签。

生产走 JWKS（对接 sso 统一身份，支持密钥轮换）；本期自建鉴权走 HS256。
接口不变：后续只换验签来源，不换 claims 契约。
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
from jwt import PyJWKClient

from eap.errors import Unauthenticated
from eap.settings import AuthSettings

log = logging.getLogger(__name__)

CLAIM_USER_TYPE = "user_type"
CLAIM_ROLES = "roles"
CLAIM_DATA_SCOPE = "data_scope"


class TokenError(Unauthenticated):
    pass


@dataclass(slots=True)
class Claims:
    user_id: str
    roles: tuple[str, ...] = ()
    data_scope: str = ""
    user_type: str = ""
    token_version: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


def issue_access_token(
    cfg: AuthSettings,
    *,
    subject: str,
    user_type: str,
    roles: list[str],
    data_scope: str = "",
    token_version: int = 1,
    ttl_s: int = 3600,
) -> tuple[str, int]:
    """返回 (token, expires_in_s)。"""
    now = datetime.now(UTC)
    payload = {
        "sub": subject,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_s)).timestamp()),
        "jti": uuid.uuid4().hex,
        CLAIM_USER_TYPE: user_type,
        CLAIM_ROLES: roles,
        CLAIM_DATA_SCOPE: data_scope,
        "tv": token_version,
    }
    if cfg.issuer:
        payload["iss"] = cfg.issuer
    if cfg.audience:
        payload["aud"] = cfg.audience
    token = jwt.encode(payload, cfg.jwt_secret.get_secret_value(), algorithm=cfg.algorithms[0])
    return token, ttl_s


def new_refresh_token() -> tuple[str, str]:
    """返回 (明文, 落库哈希)。明文只返回给客户端一次。"""
    plaintext = secrets.token_urlsafe(48)
    return plaintext, hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def hash_refresh_token(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


class TokenVerifier:
    """签名校验 + claims 规范化。"""

    def __init__(self, cfg: AuthSettings, *, http_timeout: float = 5.0) -> None:
        self._cfg = cfg
        self._jwk_client: PyJWKClient | None = None
        if cfg.mode == "jwks":
            if not cfg.jwks_url:
                raise ValueError("auth.mode=jwks 需要 jwks_url")
            self._jwk_client = PyJWKClient(cfg.jwks_url, cache_keys=True, timeout=http_timeout)
        if cfg.mode == "hs256" and not cfg.jwt_secret.get_secret_value():
            raise ValueError("auth.mode=hs256 需要 jwt_secret")

    def verify(self, token: str) -> Claims:
        if not token:
            raise TokenError("缺少访问令牌")
        try:
            if self._cfg.mode == "jwks":
                key = self._jwk_client.get_signing_key_from_jwt(token).key  # type: ignore[union-attr]
            else:
                key = self._cfg.jwt_secret.get_secret_value()
            payload = jwt.decode(
                token,
                key,
                algorithms=self._cfg.algorithms,
                audience=self._cfg.audience or None,
                issuer=self._cfg.issuer or None,
                leeway=self._cfg.leeway_s,
                options={"require": ["exp", "sub"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise TokenError("令牌已过期") from exc
        except jwt.InvalidTokenError as exc:
            log.warning("令牌校验失败: %s", type(exc).__name__)
            raise TokenError("令牌无效") from exc

        sub = str(payload.get("sub") or "").strip()
        if not sub:
            raise TokenError("令牌缺少 sub")
        roles = payload.get(CLAIM_ROLES) or payload.get("authorities") or []
        if isinstance(roles, str):
            roles = [roles]
        return Claims(
            user_id=sub,
            roles=tuple(str(r) for r in roles),
            data_scope=str(payload.get(CLAIM_DATA_SCOPE) or ""),
            user_type=str(payload.get(CLAIM_USER_TYPE) or ""),
            token_version=int(payload.get("tv") or 0),
            raw=payload,
        )


def fetch_jwks(url: str) -> dict[str, Any]:
    with httpx.Client(timeout=5.0) as c:
        r = c.get(url)
        r.raise_for_status()
        return r.json()
