"""限流：统一实现，三种部署形态。

设计立场（对应评审项"限流统一治理"）：
- 计数点唯一：只在 MCP Gateway 与平台网关做准入，下游不再重复计数。
- 生产必须用 Redis（多副本一致）；内存实现只在 local/test 可用，选了就启动失败。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Protocol

from eap.errors import RateLimited
from eap.settings import Settings

log = logging.getLogger(__name__)


@dataclass(slots=True)
class RateDecision:
    allowed: bool
    remaining: int
    retry_after_s: float
    limit: int

    def raise_if_denied(self, scope: str = "") -> None:
        if not self.allowed:
            raise RateLimited(
                f"已达限流阈值（{scope or 'global'}）",
                retry_after_s=self.retry_after_s,
                details={"limit": self.limit, "retry_after_s": round(self.retry_after_s, 2)},
            )


class RateLimiter(Protocol):
    async def acquire(self, key: str, *, limit: int, window_s: int) -> RateDecision: ...


class RedisRateLimiter:
    """固定窗口计数。窗口边界内允许 limit 次。

    用 INCR + PEXPIRE 而不是 Lua，牺牲极小的边界精度换取可读与可运维；
    若需严格令牌桶，替换本类即可，接口不变。
    """

    def __init__(self, client, *, prefix: str = "eap:rl:") -> None:
        self._client = client
        self._prefix = prefix

    async def acquire(self, key: str, *, limit: int, window_s: int) -> RateDecision:
        rk = f"{self._prefix}{key}"
        pipe = self._client.pipeline()
        pipe.incr(rk)
        pipe.pttl(rk)
        count, pttl = await pipe.execute()
        if pttl is None or pttl < 0:
            await self._client.pexpire(rk, window_s * 1000)
            pttl = window_s * 1000
        allowed = int(count) <= limit
        return RateDecision(
            allowed=allowed, remaining=max(0, limit - int(count)), retry_after_s=max(0.001, pttl / 1000), limit=limit
        )


class InMemoryRateLimiter:
    """仅限 local/test。生产构造即抛错，避免"以为有分布式限流其实没有"。"""

    def __init__(self, *, environment: str = "local") -> None:
        if environment in ("staging", "prod"):
            raise RuntimeError("InMemoryRateLimiter 不允许用于 staging/prod；请配置 Redis")
        self._buckets: dict[str, tuple[int, float]] = {}
        log.warning("使用内存限流：仅适用于单实例开发环境")

    async def acquire(self, key: str, *, limit: int, window_s: int) -> RateDecision:
        now = time.monotonic()
        count, start = self._buckets.get(key, (0, now))
        if now - start >= window_s:
            count, start = 0, now
        count += 1
        self._buckets[key] = (count, start)
        return RateDecision(
            allowed=count <= limit,
            remaining=max(0, limit - count),
            retry_after_s=max(0.001, window_s - (now - start)),
            limit=limit,
        )


def build_rate_limiter(settings: Settings) -> RateLimiter:
    if settings.redis.url:
        import redis.asyncio as aioredis

        client = aioredis.from_url(
            settings.redis.url,
            socket_timeout=settings.redis.socket_timeout_s,
            socket_connect_timeout=settings.redis.socket_timeout_s,
            decode_responses=True,
        )
        log.info("限流后端: Redis")
        return RedisRateLimiter(client, prefix=f"{settings.redis.key_prefix}rl:")
    return InMemoryRateLimiter(environment=settings.environment)
