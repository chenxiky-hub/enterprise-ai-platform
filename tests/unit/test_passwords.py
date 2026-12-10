from __future__ import annotations

import pytest

from eap.security.passwords import hash_password, verify_password


def test_hash_and_verify():
    h = hash_password("Correct@123")
    assert h.startswith("scrypt$")
    assert "Correct@123" not in h  # 明文绝不入库
    assert verify_password("Correct@123", h)
    assert not verify_password("wrong-pass", h)


def test_same_password_different_salt():
    assert hash_password("Same@1234") != hash_password("Same@1234")


def test_short_password_rejected():
    with pytest.raises(ValueError):
        hash_password("short")


def test_malformed_hash_is_safe():
    assert not verify_password("x", "not-a-valid-hash")
    assert not verify_password("x", "")
