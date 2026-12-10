"""API Key 的加密存储。

为什么必须加密：厂商 Key 是可直接花钱的凭据。数据库备份、只读副本、
DBA 账号、慢查询日志都可能把它带出去。

方案：AES-256-GCM（带认证，篡改会被发现），密钥由 `EAP_SECURITY__SECRET_KEY`
经 HKDF 派生。落地格式 ``v1:<base64(nonce||ciphertext)>``，便于将来轮换算法。

纪律：
* **接口永不回传明文**，只回 ``sk-…a1b2`` 形态的提示；
* 解密只在构造 provider 的那一刻发生，不进入日志与异常信息。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from typing import Final

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_VERSION: Final = "v1"
_NONCE_LEN: Final = 12


class SecretBox:
    """对称加解密器。secret_key 为空时不可用（生产由 validator 强制要求）。"""

    def __init__(self, secret_key: str) -> None:
        if not secret_key:
            raise ValueError("未配置 EAP_SECURITY__SECRET_KEY，无法加密/解密模型 Key")
        # 固定派生：主密钥 → 32 字节数据密钥（加盐区分用途，避免跨用途复用）
        self._key = hashlib.sha256(b"eap.model-vendor.v1|" + secret_key.encode("utf-8")).digest()
        self._aes = AESGCM(self._key)

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        nonce = os.urandom(_NONCE_LEN)
        ct = self._aes.encrypt(nonce, plaintext.encode("utf-8"), None)
        return f"{_VERSION}:{base64.b64encode(nonce + ct).decode('ascii')}"

    def decrypt(self, token: str) -> str:
        if not token:
            return ""
        try:
            version, payload = token.split(":", 1)
            if version != _VERSION:
                raise ValueError(f"不支持的密文版本: {version}")
            raw = base64.b64decode(payload)
        except (ValueError, TypeError) as exc:
            raise ValueError("密文格式不正确") from exc
        nonce, ct = raw[:_NONCE_LEN], raw[_NONCE_LEN:]
        try:
            return self._aes.decrypt(nonce, ct, None).decode("utf-8")
        except Exception as exc:  # 篡改或密钥不对
            raise ValueError("密文校验失败（密钥不匹配或被篡改）") from exc


def normalize_secret(raw: str) -> str:
    """规范化用户粘贴的凭据。

    最常见的手误：把整串 ``Authorization: Bearer xxx`` 粘进"API Key"字段，
    或复制时带进换行/引号。这些错误的表现是上游 401，
    而界面上一切"看起来正常"——所以必须在入库前归一。
    """
    s = (raw or "").strip()
    # 用词边界匹配，避免把以 "bearer"/"token" 开头的普通 key 误伤
    s = re.sub(r"^authorization\s*:\s*", "", s, flags=re.I)
    s = re.sub(r"^bearer\b\s*", "", s, flags=re.I)
    s = re.sub(r"^token\b\s*", "", s, flags=re.I)
    return s.strip().strip('"').strip("'").strip()


def key_hint(api_key: str) -> str:
    """界面展示用：只露末 4 位，前缀固定成 sk-…。"""
    k = api_key.strip()
    if not k:
        return ""
    tail = k[-4:] if len(k) >= 4 else k
    return f"sk-...{tail}"


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
