"""别名 → 厂商模型名的映射。

要守住的语义：**前端只说 fast/default/strong，换厂商只改配置**。
"""

from __future__ import annotations

from eap.chat.provider import resolve_model


def test_alias_mapped_to_vendor_model():
    m = {"fast": "deepseek-chat", "default": "deepseek-chat", "strong": "deepseek-reasoner"}
    assert resolve_model(m, "strong") == "deepseek-reasoner"
    assert resolve_model(m, "fast") == "deepseek-chat"


def test_unmapped_alias_passes_through():
    """没配映射时原样透传：直接把真实模型名当别名用也能跑。"""
    assert resolve_model({}, "qwen-plus") == "qwen-plus"


def test_partial_map_falls_back_to_alias():
    m = {"strong": "glm-4-plus"}
    assert resolve_model(m, "default") == "default"  # 没配就走别名本身
    assert resolve_model(m, "strong") == "glm-4-plus"
