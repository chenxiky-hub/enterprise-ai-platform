from __future__ import annotations

import pytest

from eap.errors import RateLimited
from eap.ratelimit import InMemoryRateLimiter


async def test_allows_within_limit_then_denies():
    rl = InMemoryRateLimiter(environment="test")
    for _ in range(3):
        assert (await rl.acquire("k", limit=3, window_s=60)).allowed
    decision = await rl.acquire("k", limit=3, window_s=60)
    assert not decision.allowed
    assert decision.retry_after_s > 0
    with pytest.raises(RateLimited):
        decision.raise_if_denied("tool:ifs.order_status")


async def test_keys_are_independent():
    rl = InMemoryRateLimiter(environment="test")
    await rl.acquire("a", limit=1, window_s=60)
    assert (await rl.acquire("b", limit=1, window_s=60)).allowed


def test_in_memory_forbidden_in_prod():
    """内存限流在多副本下不成立，生产必须 Redis —— 构造即失败。"""
    with pytest.raises(RuntimeError):
        InMemoryRateLimiter(environment="prod")
    with pytest.raises(RuntimeError):
        InMemoryRateLimiter(environment="staging")
