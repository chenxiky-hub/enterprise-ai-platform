"""多厂商模型目录：注册、解析、配置校验。

要守住的语义：
  * 配 N 个厂商、每个厂商挂 N 个模型，前端按厂商分组选
  * id 与 alias 都能定位到同一个模型
  * 配置错误在**启动时**就炸，而不是等用户选中才失败
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from eap.chat.models import ModelRegistry
from eap.errors import InvalidRequest
from eap.settings import Settings

MULTI = {
    "provider": "replay",
    "vendors": {
        "deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-ds"},
        "qwen": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "api_key": "sk-qw"},
    },
    "models": [
        {
            "id": "deepseek-chat",
            "vendor": "deepseek",
            "model": "deepseek-chat",
            "label": "DeepSeek V3",
            "aliases": ["fast", "default"],
        },
        {
            "id": "deepseek-reasoner",
            "vendor": "deepseek",
            "model": "deepseek-reasoner",
            "label": "DeepSeek R1",
            "aliases": ["strong"],
            "reasoning": True,
        },
        {"id": "qwen-max", "vendor": "qwen", "model": "qwen-max", "label": "通义千问 Max"},
    ],
    "default_model": "deepseek-chat",
}


def _s(chat: dict | None = None) -> Settings:
    return Settings(environment="local", chat=chat or MULTI)


def test_catalog_lists_all_vendors():
    reg = ModelRegistry(_s())
    items = reg.catalog()
    assert len(items) == 3
    assert {i["vendor"] for i in items} == {"deepseek", "qwen"}
    assert [i["id"] for i in items if i["is_default"]] == ["deepseek-chat"]


def test_resolve_by_id_and_alias():
    reg = ModelRegistry(_s())
    assert reg.resolve("qwen-max")[0].model == "qwen-max"
    assert reg.resolve("strong")[0].id == "deepseek-reasoner"  # 别名
    assert reg.resolve("default")[0].id == "deepseek-chat"


def test_resolve_routes_to_right_vendor():
    reg = ModelRegistry(_s())
    spec, vendor = reg.resolve("qwen-max")
    assert spec.vendor == "qwen"
    assert vendor.base_url.endswith("compatible-mode/v1")
    assert vendor.api_key == "sk-qw"


def test_unknown_model_raises_400_with_available():
    reg = ModelRegistry(_s())
    with pytest.raises(InvalidRequest) as ei:
        reg.resolve("gpt-9")
    assert ei.value.http_status == 400
    assert "available" in (ei.value.details or {})


def test_model_pointing_to_missing_vendor_fails_at_startup():
    bad = {**MULTI, "models": [{"id": "x", "vendor": "nope", "model": "x"}]}
    with pytest.raises(ValidationError) as ei:
        _s(bad)
    assert "不存在的厂商" in str(ei.value)


def test_duplicate_alias_fails_at_startup():
    bad = {
        **MULTI,
        "models": [
            {"id": "a", "vendor": "deepseek", "model": "a", "aliases": ["fast"]},
            {"id": "b", "vendor": "qwen", "model": "b", "aliases": ["fast"]},
        ],
    }
    with pytest.raises(ValidationError) as ei:
        _s(bad)
    assert "别名" in str(ei.value)


def test_legacy_single_vendor_still_works():
    """老配置（只有 allowed_models + model_map）应自动合成为目录。"""
    reg = ModelRegistry(
        _s(
            {
                "provider": "replay",
                "allowed_models": ["fast", "strong"],
                "model_map": {"fast": "deepseek-chat", "strong": "deepseek-reasoner"},
            }
        )
    )
    items = reg.catalog()
    assert len(items) == 2
    assert reg.resolve("strong")[0].model == "deepseek-reasoner"
    assert all(i["vendor"] == "default" for i in items)
