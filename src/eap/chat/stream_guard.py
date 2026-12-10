"""带保护的模型流：并发舱壁 → 熔断 → 退避重试 → 分级降级 → 静态兜底。

抽成独立模块的原因：chat/service 里的循环已经很重（工具、事件、计量），
再把保护机制塞进去会变成一坨。这里只负责"怎么安全地把流喂上去"。

三条不可妥协的铁律：
1. **流一旦开始吐字就不能重试/降级**——用户已经看到半句话，
   再从头来一遍会出现重复文字。所以重试与降级都只发生在"一个字都没吐出去"时；
   已经开口了，就让它失败，由上层如实报错。
2. **整条降级链共享一个 deadline 预算**——L1 重试 3 次再走 L2、L3，
   最坏情况用户等几十秒。预算耗尽后不再尝试下一级：宁可快失败，也不慢折磨。
3. **L4 静态兜底必须如实告知"什么都没执行"**——它只允许出现在
   对话类请求（上层传 allow_static_fallback=True）；
   工具/任务类请求直接失败。给一个假的"已完成"比报错严重得多。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from eap.chat.provider import ChatProvider, Chunk, UpstreamError, UpstreamUnavailable
from eap.resilience import (
    BreakerOpen,
    QueueTimeout,
    backoff_delay,
    get_guard,
    is_retryable,
    mark_degraded,
    mark_retry,
)

log = logging.getLogger(__name__)

FallbackFactory = Callable[[], tuple[ChatProvider, str, str] | None]  # (provider, vendor, model)

# 切换下一级候选前要求剩余预算下限：剩 2 秒只够握手不够出答案，
# 与其让用户等到一半超时，不如直接进 L4 / 失败。
MIN_NEXT_CANDIDATE_S = 2.0

# L4 静态兜底文案：必须让用户明确知道 (a) 这是兜底 (b) 什么都没执行。
# 措辞不能出现"已完成/已提交"等任何任务语义。
STATIC_FALLBACK_TEXT = (
    "抱歉，模型服务当前不可用，本条消息由系统兜底生成，未执行任何业务操作、未调用任何工具。"
    "请稍后重试；若持续失败，请联系平台管理员。"
)


@dataclass(frozen=True, slots=True)
class Candidate:
    """降级链上的一个候选。provider 已构建好（纯配置构造，无 I/O）。"""

    provider: ChatProvider
    vendor: str  # 熔断/舱壁的 key（厂商名）
    model: str  # 发给厂商的真实模型名
    key: str = ""  # 目录 id（元数据用）


def _report(outcome: dict[str, Any] | None, **kv: Any) -> None:
    if outcome is not None:
        outcome.update(kv)


async def guarded_stream(
    *,
    provider: ChatProvider,
    vendor: str,
    messages: list[dict[str, Any]],
    model: str,
    tools: list[dict[str, Any]] | None = None,
    chain: Sequence[Candidate] | None = None,
    fallback: FallbackFactory | None = None,
    deadline_s: float = 0.0,
    allow_static_fallback: bool = False,
    outcome: dict[str, Any] | None = None,
) -> AsyncIterator[Chunk]:
    """带保护的流。链式候选按序尝试，全部失败后按 allow_static_fallback 决定 L4 行为。

    outcome（可选，原地写入）：调用方用来知道"最终是谁服务的"——
      switched / degraded / static / provider / vendor / model / key
    跨工具轮保持降级选择、DONE 事件元数据、用量记账都依赖它。
    """
    guard = get_guard()
    cfg = await guard.store.refresh()

    # 组装尝试序列：主模型 + 链上候选。旧的 fallback 单级参数包装成单元素链（兼容）。
    attempts: list[tuple[ChatProvider, str, str, str]] = [(provider, vendor, model, "")]
    if chain:
        attempts += [(c.provider, c.vendor, c.model, c.key) for c in chain]
    elif fallback is not None:
        fb = fallback()
        if fb is not None:
            fb_provider, fb_vendor, fb_model = fb
            attempts.append((fb_provider, fb_vendor, fb_model, ""))

    started = time.monotonic()
    attempt = 0  # 当前候选内的重试计数（每个候选独立重置）
    idx = 0

    while idx < len(attempts):
        cur_provider, cur_vendor, cur_model, cur_key = attempts[idx]
        st = None
        emitted = False
        try:
            st = await guard.acquire(cur_vendor)
            async for chunk in cur_provider.stream(messages=messages, model=cur_model, tools=tools):
                emitted = True
                _report(
                    outcome,
                    provider=getattr(cur_provider, "name", "unknown"),
                    vendor=cur_vendor,
                    model=cur_model,
                    key=cur_key,
                )
                yield chunk
            guard.release(cur_vendor, st, ok=True)
            _report(outcome, switched=idx > 0, degraded=idx > 0, static=False)
            return
        except (UpstreamUnavailable, UpstreamError, BreakerOpen, QueueTimeout) as exc:
            # 4xx（参数/鉴权）不算上游故障，别让它污染熔断计数
            if st is not None:
                guard.release(cur_vendor, st, ok=isinstance(exc, UpstreamError))
            if emitted:
                raise

            if isinstance(exc, (UpstreamUnavailable, UpstreamError)) and is_retryable(exc) and attempt < cfg.retry_max:
                attempt += 1
                mark_retry(cur_vendor)
                delay = backoff_delay(attempt - 1, cfg.retry_base_ms)
                log.warning("模型调用失败（%s），%.2fs 后第 %d 次重试", exc, delay, attempt)
                await asyncio.sleep(delay)
                continue

            # 本候选放弃：考虑预算后切下一级
            idx += 1
            attempt = 0
            if idx >= len(attempts):
                break
            if deadline_s > 0 and (time.monotonic() - started) > deadline_s - MIN_NEXT_CANDIDATE_S:
                log.warning(
                    "降级预算耗尽（%.1fs/%.1fs），不再尝试第 %d 级候选",
                    time.monotonic() - started,
                    deadline_s,
                    idx + 1,
                )
                break
            mark_degraded(vendor, from_vendor=vendor, from_model=model, to_model=attempts[idx][2])
            _report(outcome, switched=True, degraded=True, provider="", vendor="", model="", key="")
            yield Chunk(
                kind="degraded",
                text=f"主模型 {vendor}/{model} 不可用，已降级到 {attempts[idx][1]}/{attempts[idx][2]}",
            )
            log.warning("主模型 %s/%s 不可用，降级到 %s/%s", vendor, model, attempts[idx][1], attempts[idx][2])
            continue
        except BaseException:
            if st is not None:
                guard.release(cur_vendor, st, ok=False)
            raise

    # 全部候选失败 → L4 判定：只允许对话类请求拿静态兜底，且必须一个字都没吐过
    if emitted:
        raise UpstreamUnavailable("模型服务不可用（流中断后无法降级）")
    if allow_static_fallback:
        mark_degraded(vendor, from_vendor=vendor, from_model=model, to_model="static")
        _report(outcome, switched=True, degraded=True, static=True, provider="static", vendor="", model="", key="")
        yield Chunk(kind="degraded", text="全部模型候选不可用，进入静态兜底")
        yield Chunk(kind="text", text=STATIC_FALLBACK_TEXT)
        return
    raise UpstreamUnavailable("模型服务不可用（所有候选均失败）")


def fallback_factory(
    build: Callable[[], tuple[ChatProvider, str, str] | None],
) -> FallbackFactory:
    """包一层：构建失败（配置错了）不能把主流程也带走。"""

    def _factory() -> tuple[ChatProvider, str, str] | None:
        try:
            return build()
        except Exception as exc:
            log.warning("备用模型不可用，放弃降级：%s", exc)
            return None

    return _factory


__all__ = [
    "STATIC_FALLBACK_TEXT",
    "BreakerOpen",
    "Candidate",
    "fallback_factory",
    "guarded_stream",
]
