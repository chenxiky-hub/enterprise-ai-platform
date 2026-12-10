from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest

from eap.security import TokenError, TokenVerifier
from eap.settings import AuthSettings

SECRET = "test-secret-please-change-0123456789"


def _cfg(**kw) -> AuthSettings:
    return AuthSettings(mode="hs256", jwt_secret=SECRET, **kw)


def _token(payload: dict, secret: str = SECRET) -> str:
    return jwt.encode(payload, secret, algorithm="HS256")


def _future() -> int:
    return int((datetime.now(UTC) + timedelta(minutes=5)).timestamp())


def test_verify_ok():
    v = TokenVerifier(_cfg())
    claims = v.verify(
        _token({"sub": "wuchuanbang", "roles": ["it_admin"], "data_scope": "warehouse=NB", "exp": _future()})
    )
    assert claims.user_id == "wuchuanbang"
    assert claims.roles == ("it_admin",)
    assert claims.data_scope == "warehouse=NB"


def test_expired_token_rejected():
    v = TokenVerifier(_cfg())
    past = int((datetime.now(UTC) - timedelta(minutes=1)).timestamp())
    with pytest.raises(TokenError):
        v.verify(_token({"sub": "u", "exp": past}))


def test_wrong_secret_rejected():
    v = TokenVerifier(_cfg())
    with pytest.raises(TokenError):
        v.verify(_token({"sub": "u", "exp": _future()}, secret="another-secret"))


def test_empty_token_rejected():
    with pytest.raises(TokenError):
        TokenVerifier(_cfg()).verify("")


def test_hs256_without_secret_fails_fast():
    with pytest.raises(ValueError):
        TokenVerifier(AuthSettings(mode="hs256", jwt_secret=""))


def test_jwks_mode_requires_url():
    with pytest.raises(ValueError):
        TokenVerifier(AuthSettings(mode="jwks", jwks_url=""))
