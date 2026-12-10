"""口令哈希。

选 scrypt（stdlib hashlib，无需第三方依赖、无供应链风险）：
参数 N=2^14, r=8, p=1，单次约 40-80ms，符合 OWASP 对交互式登录的建议区间。
哈希串自带参数，未来提升强度可平滑迁移。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os

_N, _R, _P, _DKLEN = 2**14, 8, 1, 32
_MAXMEM = 64 * 1024 * 1024
_PREFIX = "scrypt"


def hash_password(password: str) -> str:
    if not password or len(password) < 8:
        raise ValueError("口令长度至少 8 位")
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN, maxmem=_MAXMEM)
    return "$".join(
        [_PREFIX, str(_N), str(_R), str(_P), base64.b64encode(salt).decode(), base64.b64encode(dk).decode()]
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        prefix, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if prefix != _PREFIX:
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        dk = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected), maxmem=_MAXMEM
        )
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False
