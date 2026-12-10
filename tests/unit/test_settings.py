from __future__ import annotations

import pytest
from pydantic import ValidationError

from eap.settings import Settings

PROD_OK = {
    "environment": "prod",
    "auth": {"mode": "hs256", "jwt_secret": "x" * 32},
    "redis": {"url": "redis://127.0.0.1:6379/0"},
    "systems": {"ifs_base_url": "http://ifs.internal"},
    "otel": {"otlp_endpoint": "http://otel:4318/v1/traces"},
    "llm_mode": "gateway",
    "db": {"auto_create": False},
    "security": {"secret_key": "prod-master-key-0123456789abcdef"},
    "chat": {
        "provider": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-test-0123456789",
    },
}


def test_local_defaults_are_permissive():
    s = Settings(environment="local")
    assert s.auth.mode == "disabled"
    assert not s.is_prod


def test_prod_rejects_disabled_auth():
    cfg = PROD_OK | {"auth": {"mode": "disabled"}}
    with pytest.raises(ValidationError) as ei:
        Settings(**cfg)
    assert "auth" in str(ei.value).lower()


def test_prod_rejects_missing_redis():
    cfg = PROD_OK | {"redis": {"url": ""}}
    with pytest.raises(ValidationError) as ei:
        Settings(**cfg)
    assert "redis" in str(ei.value).lower()


def test_openai_provider_requires_credentials():
    """provider=openai 却没配 base_url / api_key —— 启动就该失败，而不是等用户发第一条消息。"""
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as ei:
        Settings(environment="local", chat={"provider": "openai"})
    msg = str(ei.value)
    assert "EAP_CHAT__BASE_URL" in msg and "EAP_CHAT__API_KEY" in msg


def test_openai_provider_ok_with_key():
    s = Settings(
        environment="local",
        chat={
            "provider": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-x",
        },
    )
    assert s.chat.provider == "openai"


def test_gateway_alias_still_accepted():
    """早期写法 provider=gateway 仍可读，自动归一为 openai。"""
    s = Settings(
        environment="local",
        chat={
            "provider": "gateway",
            "base_url": "https://x/v1",
            "api_key": "sk-x",
        },
    )
    assert s.chat.provider == "openai"


def test_prod_rejects_stub_llm():
    with pytest.raises(ValidationError):
        Settings(**(PROD_OK | {"llm_mode": "stub"}))


def test_prod_rejects_missing_ifs_base_url():
    cfg = PROD_OK | {"systems": {"ifs_base_url": ""}}
    with pytest.raises(ValidationError):
        Settings(**cfg)


def test_prod_rejects_approval_auto():
    with pytest.raises(ValidationError):
        Settings(**PROD_OK, approval_mode="auto")


def test_prod_accepts_full_config():
    s = Settings(**PROD_OK)
    assert s.is_prod


def test_unknown_setting_is_rejected():
    """打错变量名必须报错，不能静默忽略。"""
    with pytest.raises(ValidationError):
        Settings(environment="local", typo_field=1)


def test_secret_is_not_exposed_by_repr():
    s = Settings(environment="local", auth={"mode": "hs256", "jwt_secret": "SUPER-SECRET-VALUE"})
    assert "SUPER-SECRET-VALUE" not in repr(s)
