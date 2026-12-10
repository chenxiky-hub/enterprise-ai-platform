"""凭据归一化：把"粘错格式"这类手误挡在入库之前。

真实事故：用户把 `Bearer <key>` 整串粘进 API Key 字段，
平台于是发出 `Authorization: Bearer Bearer <key>`，上游 401，
但界面上一切"看起来正常"。
"""

from __future__ import annotations

from eap.security.secrets import normalize_secret

KEY = "60ztKH9OFxwJMuq1jb9pvAWM5lmGQgyd"


def test_plain_key_unchanged():
    assert normalize_secret(KEY) == KEY


def test_strips_bearer_prefix():
    assert normalize_secret(f"Bearer {KEY}") == KEY
    assert normalize_secret(f"bearer {KEY}") == KEY
    assert normalize_secret(f"BEARER   {KEY}") == KEY


def test_strips_authorization_header():
    assert normalize_secret(f"Authorization: Bearer {KEY}") == KEY
    assert normalize_secret(f"authorization:{KEY}") == KEY


def test_strips_whitespace_and_quotes():
    assert normalize_secret(f"  {KEY}\n") == KEY
    assert normalize_secret(f'"{KEY}"') == KEY
    assert normalize_secret(f"'{KEY}'") == KEY


def test_empty_is_empty():
    assert normalize_secret("") == ""
    assert normalize_secret("   ") == ""
    assert normalize_secret("Bearer ") == ""


def test_does_not_mangle_key_starting_with_b():
    # 以 b 开头的普通 key 不能被误剥
    assert normalize_secret("bq3xyz") == "bq3xyz"
