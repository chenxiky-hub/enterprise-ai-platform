"""缓存命中 token 提取：各厂商字段名统一收口。

宁缺毋假：字段认不出就按 0——把没命中算成命中，账单会少收钱还看起来很准。
"""

from __future__ import annotations

from eap.observability.usage import cached_tokens_from_usage


def test_deepseek_field() -> None:
    usage = {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 400, "completion_tokens": 50}
    assert cached_tokens_from_usage(usage, 1000) == 400


def test_openai_details_field() -> None:
    usage = {
        "prompt_tokens": 1000,
        "completion_tokens": 50,
        "prompt_tokens_details": {"cached_tokens": 256},
    }
    assert cached_tokens_from_usage(usage, 1000) == 256


def test_anthropic_read_field() -> None:
    # cache_creation 是"写缓存"的加价档，不是命中，不能计入
    usage = {"prompt_tokens": 900, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 100}
    assert cached_tokens_from_usage(usage, 900) == 300


def test_unknown_structure_is_zero() -> None:
    assert cached_tokens_from_usage({"prompt_tokens": 100}, 100) == 0
    assert cached_tokens_from_usage(None, 100) == 0
    assert cached_tokens_from_usage({}, 0) == 0


def test_negative_and_over_clamped() -> None:
    # 负数压回 0；命中超过输入说明上游口径异常，压回输入数
    assert cached_tokens_from_usage({"prompt_cache_hit_tokens": -5}, 100) == 0
    assert cached_tokens_from_usage({"prompt_cache_hit_tokens": 500}, 100) == 100
