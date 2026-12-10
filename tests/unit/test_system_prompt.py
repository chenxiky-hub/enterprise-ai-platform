"""系统提示词必须携带真实身份。

踩过的坑：用户问"你用的哪个模型"，模型老实回答"无法确认"——
因为它确实不知道，平台也没告诉它。这种回答对排查毫无帮助。
"""

from __future__ import annotations

from eap.chat.service import SYSTEM_PROMPT, build_system_prompt


def test_prompt_carries_model_and_vendor():
    p = build_system_prompt(model="deepseek-v4-flash", vendor="deepseek", base_url="https://api.deepseek.com/v1")
    assert "deepseek-v4-flash" in p
    assert "deepseek" in p
    assert "api.deepseek.com" in p


def test_prompt_only_shows_host_not_full_url_path():
    """端点只露域名，避免把内部路径前缀（如 /openai）写进对话。"""
    p = build_system_prompt(model="m", vendor="v", base_url="https://llm.example.com/openai/v1")
    assert "llm.example.com" in p
    assert "/openai/v1" not in p


def test_base_prompt_keeps_business_rules():
    p = build_system_prompt(model="m", vendor="v", base_url="")
    assert "禁止凭记忆回答" in p  # 原有规则不能被覆盖掉
    assert SYSTEM_PROMPT in p
