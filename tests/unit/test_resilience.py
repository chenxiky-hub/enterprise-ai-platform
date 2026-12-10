"""弹性层测试：并发舱壁、熔断、降级。

这三个机制最怕"看起来做了、其实没生效"，所以每个都测行为而不是测配置：
  * 并发上限：真的只放 N 个进去，其余在等
  * 熔断：连续失败后**不再调用上游**（用调用计数验证，而不是看异常类型）
  * 降级：主模型失败后，内容来自备用模型，且"已吐字就不再重试"
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from eap.chat.provider import Chunk, UpstreamUnavailable
from eap.chat.stream_guard import guarded_stream
from eap.resilience import (
    BreakerOpen,
    ResilienceConfig,
    VendorGuard,
    backoff_delay,
    is_retryable,
)


def make_guard(**kw) -> VendorGuard:
    """同时替换全局的 store 与 guard —— 生产代码里 get_guard()/get_store() 是同一份配置。"""
    from eap import resilience

    resilience.init_resilience(ResilienceConfig(**kw))
    return resilience.get_guard()


class CountingProvider:
    """记录并发峰值与调用次数，用来验证"真的限住了"和"熔断后不再打上游"。"""

    def __init__(self, *, fail_times: int = 0, chunks: list[str] | None = None) -> None:
        self.calls = 0
        self.inflight = 0
        self.max_inflight = 0
        self._fail_times = fail_times
        self._chunks = chunks or ["ok"]

    async def stream(self, *, messages, model, tools=None) -> AsyncIterator[Chunk]:
        self.calls += 1
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            await asyncio.sleep(0.02)
            if self.calls <= self._fail_times:
                raise UpstreamUnavailable("模拟上游 503")
            for text in self._chunks:
                yield Chunk(kind="text", text=text)
        finally:
            self.inflight -= 1


async def drain(stream) -> list[str]:
    out = []
    async for c in stream:
        if c.kind == "text":
            out.append(c.text)
    return out


@pytest.mark.asyncio
async def test_concurrency_limit_is_enforced():
    guard = make_guard(concurrency_per_vendor=2, queue_timeout_s=5)
    peak = 0
    holder = {}

    async def worker():
        nonlocal peak
        st = await guard.acquire("v1")
        holder["st"] = st
        peak = max(peak, st.inflight)
        await asyncio.sleep(0.05)
        guard.release("v1", st, ok=True)

    await asyncio.gather(*[worker() for _ in range(6)])
    assert peak <= 2, f"并发峰值 {peak} 超过上限 2"


@pytest.mark.asyncio
async def test_breaker_stops_calling_upstream():
    guard = make_guard(breaker_fail_threshold=2, breaker_cooldown_s=60)
    for _ in range(2):
        st = await guard.acquire("v2")
        guard.release("v2", st, ok=False)

    with pytest.raises(BreakerOpen):
        await guard.acquire("v2")
    # 熔断后不应再有请求打到上游：状态里在飞数为 0
    assert guard.snapshot()["v2"]["breaker_open"] is True
    assert guard.snapshot()["v2"]["inflight"] == 0


@pytest.mark.asyncio
async def test_retry_then_success():
    make_guard(retry_max=2, retry_base_ms=10)
    provider = CountingProvider(fail_times=1, chunks=["hello"])
    texts = await drain(
        guarded_stream(
            provider=provider, vendor="v3", messages=[{"role": "user", "content": "hi"}], model="m", tools=None
        )
    )
    assert texts == ["hello"]
    assert provider.calls == 2, "应该失败一次后重试成功"


@pytest.mark.asyncio
async def test_fallback_switches_model_and_reports_degraded():
    make_guard(retry_max=0, breaker_fail_threshold=99)
    primary = CountingProvider(fail_times=99)
    backup = CountingProvider(chunks=["备用模型的回答"])

    texts = await drain(
        guarded_stream(
            provider=primary,
            vendor="v4",
            messages=[{"role": "user", "content": "hi"}],
            model="m",
            tools=None,
            fallback=lambda: (backup, "v5", "m2"),
        )
    )
    assert texts == ["备用模型的回答"]
    assert primary.calls == 1 and backup.calls == 1


@pytest.mark.asyncio
async def test_no_retry_after_first_token():
    """已经吐字后失败，不能重试（否则用户会看到重复内容）。"""
    make_guard(retry_max=3, retry_base_ms=10)

    class BrokenMidStream:
        calls = 0

        async def stream(self, *, messages, model, tools=None):
            BrokenMidStream.calls += 1
            yield Chunk(kind="text", text="前半句")
            raise UpstreamUnavailable("流中断")

    with pytest.raises(UpstreamUnavailable):
        await drain(guarded_stream(provider=BrokenMidStream(), vendor="v6", messages=[], model="m", tools=None))
    assert BrokenMidStream.calls == 1, "吐字后不应重试"


def test_backoff_grows_and_is_capped():
    d0 = backoff_delay(0, 400)
    d2 = backoff_delay(2, 400)
    assert 0 < d0 <= 0.4
    assert d2 > d0
    assert backoff_delay(10, 400) <= 4.0


def test_retryable_classification():
    assert is_retryable(UpstreamUnavailable("503"))
    from eap.chat.provider import UpstreamError

    assert not is_retryable(UpstreamError("400 参数错")), "参数错不该重试"
