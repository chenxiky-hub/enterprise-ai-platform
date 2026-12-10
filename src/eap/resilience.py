"""模型调用的弹性层：并发舱壁 + 熔断 + 退避重试 + 降级。

为什么必须集中在一处：
  这些保护如果散落在每个 Agent / 每个入口里，必然出现"这个入口有熔断、那个没有"。
  所有模型调用都经过 chat/service，所以闸门放在这里，一处生效全平台受益。

四个机制各自解决不同问题（别混）：
  · 并发舱壁  一个用户刷 50 并发 → 只占满他想用的那个厂商的额度，不拖垮全站
  · 熔断      上游挂了 → 快速失败（毫秒级），不再让每个请求等满 timeout
  · 退避重试  上游 429/503 抖动 → 重试能自愈；**只对幂等调用**，写操作绝不重试
  · 降级      主模型不可用 → 切备用模型继续出答案，并标记 degraded（不假装一切正常）

配置来源：数据库 > 环境变量，5 秒内生效（不需要重启）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select

from eap.observability.metrics import LLM_BREAKER_OPEN, LLM_DEGRADED, LLM_QUEUE_WAIT, LLM_RETRY

log = logging.getLogger(__name__)
_rng = __import__("random").SystemRandom()


# ---------------------------------------------------------------- 配置


@dataclass(frozen=True)
class ResilienceConfig:
    """默认值即生产可用的保守值；界面上可改的就是全部字段。"""

    concurrency_per_vendor: int = 8
    queue_timeout_s: float = 30.0
    breaker_fail_threshold: int = 5
    breaker_cooldown_s: float = 30.0
    retry_max: int = 2
    retry_base_ms: int = 400
    # 旧的单级降级目标，保留兼容；fallback_chain 非空时以链为准
    fallback_model: str = ""
    # 分级降级：有序链（目录 id / 别名）。.env 默认值由 app_factory 注入。
    fallback_chain: tuple[str, ...] = ()
    # 工具调用型请求的降级链：留空则按能力过滤后复用 fallback_chain
    fallback_chain_tools: tuple[str, ...] = ()
    # 整条链共享的 deadline（秒），0 = 不启用预算
    fallback_deadline_s: float = 30.0
    # 会话粘性 TTL（秒），0 = 不粘
    sticky_ttl_s: float = 900.0

    def merged(self, overrides: dict[str, Any]) -> ResilienceConfig:
        allowed = {f for f in self.__dataclass_fields__}
        clean = {k: v for k, v in (overrides or {}).items() if k in allowed and v is not None}
        return replace(self, **clean)


CONFIG_KEY = "resilience"
RELOAD_TTL_S = 5.0


class ConfigStore:
    """运行时配置：数据库为真相，内存缓存 5 秒。

    为什么不做成"改完立即全量刷新"：热路径每几毫秒就有一次调用，
    每次都查库会把数据库变成瓶颈。5 秒的陈旧对并发/熔断这类参数完全可以接受。
    """

    def __init__(self, defaults: ResilienceConfig) -> None:
        self._defaults = defaults
        self._cached = defaults
        self._loaded_at = 0.0
        self._sessionmaker: Any = None
        self._lock = asyncio.Lock()

    def attach(self, sessionmaker: Any) -> None:
        self._sessionmaker = sessionmaker
        self._loaded_at = 0.0

    @property
    def current(self) -> ResilienceConfig:
        return self._cached

    async def refresh(self, force: bool = False) -> ResilienceConfig:
        if self._sessionmaker is None:
            return self._defaults
        now = time.monotonic()
        if not force and now - self._loaded_at < RELOAD_TTL_S:
            return self._cached
        async with self._lock:
            if not force and time.monotonic() - self._loaded_at < RELOAD_TTL_S:
                return self._cached
            try:
                from eap.db.models import RuntimeConfig

                async with self._sessionmaker() as s:
                    row = (
                        await s.execute(select(RuntimeConfig).where(RuntimeConfig.key == CONFIG_KEY))
                    ).scalar_one_or_none()
                    values = dict(row.value or {}) if row else {}
                self._cached = self._defaults.merged(values)
            except Exception as exc:
                log.warning("运行时配置读取失败，沿用上一份：%s", exc)
            self._loaded_at = time.monotonic()
        return self._cached

    async def save(self, values: dict[str, Any], actor: str = "") -> ResilienceConfig:
        from eap.db.models import RuntimeConfig

        if self._sessionmaker is None:
            raise RuntimeError("配置存储未初始化")
        merged = self._defaults.merged(self.current.__dict__ | (values or {}))
        async with self._sessionmaker() as s:
            row = (
                await s.execute(select(RuntimeConfig).where(RuntimeConfig.key == CONFIG_KEY))
            ).scalar_one_or_none()
            payload = {
                "concurrency_per_vendor": merged.concurrency_per_vendor,
                "queue_timeout_s": merged.queue_timeout_s,
                "breaker_fail_threshold": merged.breaker_fail_threshold,
                "breaker_cooldown_s": merged.breaker_cooldown_s,
                "retry_max": merged.retry_max,
                "retry_base_ms": merged.retry_base_ms,
                "fallback_model": merged.fallback_model,
                "fallback_chain": list(merged.fallback_chain),
                "fallback_chain_tools": list(merged.fallback_chain_tools),
                "fallback_deadline_s": merged.fallback_deadline_s,
                "sticky_ttl_s": merged.sticky_ttl_s,
            }
            if row is None:
                s.add(RuntimeConfig(key=CONFIG_KEY, value=payload, updated_by=actor))
            else:
                row.value = payload
                row.updated_by = actor
            await s.commit()
        self._cached = self._defaults.merged(payload)
        self._loaded_at = time.monotonic()
        log.info("运行时配置已更新：%s", payload)
        return self._cached


# ---------------------------------------------------------------- 异常


class BreakerOpen(Exception):
    """熔断打开：快速失败，不要再打上游。"""


class QueueTimeout(Exception):
    """排队超时：系统过载，比无限等待更快告诉调用方。"""


# ---------------------------------------------------------------- 舱壁与熔断


class _VendorState:
    __slots__ = ("failures", "inflight", "limit", "opened_until", "sem")

    def __init__(self, limit: int) -> None:
        self.sem = asyncio.Semaphore(limit)
        self.limit = limit
        self.inflight = 0
        self.failures = 0
        self.opened_until = 0.0


class VendorGuard:
    def __init__(self, store: ConfigStore) -> None:
        self._store = store
        self._states: dict[str, _VendorState] = {}

    @property
    def store(self) -> ConfigStore:
        """配置必须和 guard 来自同一份，否则会出现"改了这个、生效的是另一个"。"""
        return self._store

    def _state(self, vendor: str, limit: int) -> _VendorState:
        st = self._states.get(vendor)
        # 并发上限被改小/改大：没有在飞请求时直接换一个新的信号量
        if st is None or (st.limit != limit and st.inflight == 0):
            st = _VendorState(limit)
            self._states[vendor] = st
        return st

    async def acquire(self, vendor: str) -> _VendorState:
        cfg = await self._store.refresh()
        st = self._state(vendor, cfg.concurrency_per_vendor)

        now = time.monotonic()
        if st.opened_until > now:
            LLM_BREAKER_OPEN.labels(vendor=vendor).inc()
            raise BreakerOpen(f"{vendor} 连续失败已熔断，{int(st.opened_until - now)} 秒后恢复")

        started = time.monotonic()
        try:
            await asyncio.wait_for(st.sem.acquire(), timeout=cfg.queue_timeout_s)
        except TimeoutError as exc:
            LLM_QUEUE_WAIT.labels(vendor=vendor).observe(cfg.queue_timeout_s)
            raise QueueTimeout(f"{vendor} 排队超过 {cfg.queue_timeout_s:.0f} 秒，系统繁忙") from exc
        LLM_QUEUE_WAIT.labels(vendor=vendor).observe(time.monotonic() - started)
        st.inflight += 1
        return st

    def release(self, vendor: str, st: _VendorState, *, ok: bool) -> None:
        st.inflight = max(0, st.inflight - 1)
        try:
            st.sem.release()
        except ValueError:  # 重复释放保护
            pass
        cfg = self._store.current
        if ok:
            st.failures = 0
        else:
            st.failures += 1
            if st.failures >= cfg.breaker_fail_threshold and st.opened_until <= time.monotonic():
                st.opened_until = time.monotonic() + cfg.breaker_cooldown_s
                LLM_BREAKER_OPEN.labels(vendor=vendor).inc()
                log.warning(
                    "厂商 %s 连续失败 %d 次，熔断 %.0f 秒",
                    vendor,
                    st.failures,
                    cfg.breaker_cooldown_s,
                )

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """给监控页/排障用：当前各厂商在飞数、失败数、是否熔断。"""
        now = time.monotonic()
        return {
            name: {
                "inflight": st.inflight,
                "limit": st.limit,
                "failures": st.failures,
                "breaker_open": st.opened_until > now,
                "recover_in_s": max(0, round(st.opened_until - now, 1)),
            }
            for name, st in self._states.items()
        }


# ---------------------------------------------------------------- 退避重试


def backoff_delay(attempt: int, base_ms: int) -> float:
    """指数退避 + 抖动：1x, 2x, 4x（上限 4 秒）。

    抖动是必须的：没有抖动，同一时刻失败的一批请求会同时重试，把上游再打一次。
    """

    raw = min(base_ms * (2**attempt), 4000) / 1000.0
    return raw * (0.5 + _rng.random() * 0.5)


def is_retryable(exc: BaseException) -> bool:
    """只有"上游临时不可用"才重试。

    明确不重试：参数错误、鉴权失败、配额拒绝——重试只是浪费时间和钱。
    写操作（工具调用）不在此列，由上层保证。
    """
    from eap.chat.provider import UpstreamUnavailable

    return isinstance(exc, (UpstreamUnavailable, QueueTimeout))


def mark_degraded(vendor: str, *, from_vendor: str = "", from_model: str = "", to_model: str = "") -> None:
    """记录一次降级。

    降级是**必须被看见的事件**：只打一行 debug 级日志等于没发生——
    主厂商挂了半小时没人知道，是最常见的线上事故形态。所以这里：
    指标（Prometheus）+ 结构化 ALERT 日志（供告警系统按关键字采集）。
    接入告警渠道（钉钉/webhook）时挂在这里，一处生效。
    """
    LLM_DEGRADED.labels(vendor=vendor).inc()
    log.warning(
        "ALERT model_degraded vendor=%s from=%s/%s to=%s —— 主模型不可用，已降级；请检查主厂商状态",
        vendor,
        from_vendor,
        from_model,
        to_model,
    )


def mark_retry(vendor: str) -> None:
    LLM_RETRY.labels(vendor=vendor).inc()


# ---------------------------------------------------------------- 单例

_store: ConfigStore | None = None
_guard: VendorGuard | None = None


def init_resilience(defaults: ResilienceConfig, sessionmaker: Any = None) -> tuple[ConfigStore, VendorGuard]:
    global _store, _guard
    _store = ConfigStore(defaults)
    if sessionmaker is not None:
        _store.attach(sessionmaker)
    _guard = VendorGuard(_store)
    return _store, _guard


def get_store() -> ConfigStore:
    global _store
    if _store is None:
        _store = ConfigStore(ResilienceConfig())
    return _store


def get_guard() -> VendorGuard:
    global _guard
    if _guard is None:
        _guard = VendorGuard(get_store())
    return _guard
