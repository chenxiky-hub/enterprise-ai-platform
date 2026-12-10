"""API Key 加密存储：必须可逆、可验篡改、永不回显明文。"""

from __future__ import annotations

import pytest

from eap.security.secrets import SecretBox, key_hint

KEY = "unit-test-secret-key-0123456789abcdef"
RAW = "sk-live-abcdefghijklmnop1234"


def test_roundtrip():
    box = SecretBox(KEY)
    ct = box.encrypt(RAW)
    assert ct.startswith("v1:")
    assert RAW not in ct  # 密文里不能出现明文
    assert box.decrypt(ct) == RAW


def test_same_plaintext_different_ciphertext():
    """nonce 随机：同一明文两次加密结果不同，避免"密文相同=key 相同"的信息泄露。"""
    box = SecretBox(KEY)
    assert box.encrypt(RAW) != box.encrypt(RAW)


def test_wrong_key_cannot_decrypt():
    ct = SecretBox(KEY).encrypt(RAW)
    with pytest.raises(ValueError):
        SecretBox("another-secret-key-0123456789abcdef").decrypt(ct)


def test_tampered_ciphertext_rejected():
    """GCM 带认证：改一个字节就必须失败，而不是解出垃圾。"""
    box = SecretBox(KEY)
    ct = box.encrypt(RAW)
    head, payload = ct.split(":", 1)
    flipped = payload[:-2] + ("AA" if payload[-2:] != "AA" else "BB")
    with pytest.raises(ValueError):
        box.decrypt(f"{head}:{flipped}")


def test_empty_key_is_empty_string():
    box = SecretBox(KEY)
    assert box.encrypt("") == ""
    assert box.decrypt("") == ""


def test_missing_master_key_refuses():
    with pytest.raises(ValueError, match="SECRET_KEY"):
        SecretBox("")


def test_key_hint_never_leaks_full_key():
    hint = key_hint(RAW)
    assert hint.endswith(RAW[-4:])
    assert RAW[:10] not in hint
