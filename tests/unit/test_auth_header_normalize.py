"""Authorization 头的宽容处理。

真实事故：用户把整串 "Bearer sk-eap-..." 粘进 token 字段，
客户端再加一个前缀 → 服务器收到 "Bearer Bearer sk-eap-..."，
结果 401，而用户看到的是"key 明明是对的"。
"""

from __future__ import annotations

from eap.security.api_keys import _strip_bearer, looks_like_api_key

KEY = "sk-eap-ABCdef123456789"


def test_single_bearer():
    assert _strip_bearer(f"Bearer {KEY}") == KEY


def test_double_bearer():
    assert _strip_bearer(f"Bearer Bearer {KEY}") == KEY


def test_case_and_spaces():
    assert _strip_bearer(f"  bearer    {KEY}  ") == KEY


def test_bare_key_untouched():
    assert _strip_bearer(KEY) == KEY


def test_non_key_not_matched():
    assert not looks_like_api_key("Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig")
    assert looks_like_api_key(f"Bearer {KEY}")
    assert looks_like_api_key(f"Bearer Bearer {KEY}")
