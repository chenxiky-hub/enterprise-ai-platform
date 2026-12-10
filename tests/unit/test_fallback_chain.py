"""分级降级测试：链式候选、deadline 预算、L4 分流、能力过滤、会话粘性。

原则同 test_resilience：**测行为，不测配置**。
每个用例都要能回答"如果这段代码被改坏，用户会看到什么"。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from eap.chat import stickiness
from eap.chat.fallback import build_candidates, resolve_chain_ids
from eap.chat.models import ModelRegistry
from eap.chat.provider import Chunk, UpstreamUnavailable
from eap.chat.stream_guard import (
    STATIC_FALLBACK_TEXT,
    Candidate,
    guarded_stream,
)
from eap.resilience import ResilienceConfig
from tests.conftest import make_settings


def make_guard(**kw):
    from eap import resilience

    resilience.init_resilience(ResilienceConfig(**kw))
    return resilience.get_guard()


class FakeProvider:
    """可控的成功/失败数，用来验证"第几级被真正调用"。"""

    name = "fake"

    def __init__(self, *, fail: bool = True, chunks: list[str] | None = None) -> None:
        self.calls = 0
        self._fail = fail
        self._chunks = chunks or ["ok"]

    async def stream(self, *, messages, model, tools=None) -> AsyncIterator[Chunk]:
        self.calls += 1
        if self._fail:
            raise UpstreamUnavailable("模拟 503")
        for text in self._chunks:
            yield Chunk(kind="text", text=text)


async def drain(stream) -> list[str]:
    out: list[str] = []
    async for c in stream:
        if c.kind == "text":
            out.append(c.text)
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["breaker", "queue"])
async def test_unavailable_vendor_admission_uses_backup(failure):
    from eap.resilience import BreakerOpen, QueueTimeout

    guard = make_guard(retry_max=2, breaker_fail_threshold=1)
    primary = FakeProvider()
    backup = cand("backup", fail=False, chunks=["备用模型回答"])
    if failure == "breaker":
        state = await guard.acquire("primary")
        guard.release("primary", state, ok=False)
        with pytest.raises(BreakerOpen):
            await guard.acquire("primary")
    else:
        original_acquire = guard.acquire

        async def acquire(vendor):
            if vendor == "primary":
                raise QueueTimeout("队列已满")
            return await original_acquire(vendor)

        guard.acquire = acquire

    outcome = {}
    texts = await drain(
        guarded_stream(
            provider=primary,
            vendor="primary",
            model="p",
            messages=[],
            chain=[backup],
            outcome=outcome,
        )
    )
    assert texts == ["备用模型回答"]
    assert primary.calls == 0
    assert backup.provider.calls == 1
    assert outcome["degraded"] and outcome["key"] == "backup"
    assert all(state["inflight"] == 0 for state in guard.snapshot().values())


def cand(name: str, *, fail: bool, chunks: list[str] | None = None) -> Candidate:
    return Candidate(provider=FakeProvider(fail=fail, chunks=chunks), vendor=name, model=f"{name}-m", key=name)


@pytest.mark.asyncio
async def test_chain_tries_candidates_in_order_and_reports_outcome():
    """主模型 → L2 失败 → L3 成功：顺序不能乱，outcome 必须如实指向 L3。"""
    make_guard(retry_max=0, breaker_fail_threshold=99)
    primary = FakeProvider(fail=True)
    l2, l3 = cand("l2", fail=True), cand("l3", fail=False, chunks=["来自 L3"])
    outcome: dict = {}

    texts = await drain(
        guarded_stream(
            provider=primary,
            vendor="primary",
            messages=[{"role": "user", "content": "hi"}],
            model="pm",
            chain=[l2, l3],
            outcome=outcome,
        )
    )
    assert texts == ["来自 L3"]
    assert primary.calls == 1 and l2.provider.calls == 1 and l3.provider.calls == 1
    assert outcome["degraded"] is True and outcome["switched"] is True
    assert outcome["key"] == "l3" and outcome["model"] == "l3-m"


@pytest.mark.asyncio
async def test_deadline_budget_goes_straight_to_l4():
    """预算耗尽后不再尝试下一级——宁可快失败，也不让用户等几十秒。"""
    make_guard(retry_max=0, breaker_fail_threshold=99)
    l2 = cand("l2", fail=False, chunks=["不该被调用"])
    outcome: dict = {}

    texts = await drain(
        guarded_stream(
            provider=FakeProvider(fail=True),
            vendor="primary",
            messages=[],
            model="pm",
            chain=[l2],
            deadline_s=0.001,  # 剩余预算 < 2s 的下限 → 直接进 L4
            allow_static_fallback=True,
            outcome=outcome,
        )
    )
    assert texts == [STATIC_FALLBACK_TEXT]
    assert l2.provider.calls == 0, "预算不足时不该再试下一级"
    assert outcome["static"] is True


@pytest.mark.asyncio
async def test_tool_request_never_gets_static_answer():
    """带工具的请求全部失败 → 抛错。假"已完成"比报错严重得多。"""
    make_guard(retry_max=0, breaker_fail_threshold=99)
    with pytest.raises(UpstreamUnavailable):
        await drain(
            guarded_stream(
                provider=FakeProvider(fail=True),
                vendor="primary",
                messages=[],
                model="pm",
                chain=[cand("l2", fail=True)],
                allow_static_fallback=False,
            )
        )


@pytest.mark.asyncio
async def test_static_fallback_text_claims_no_execution():
    """L4 文案必须明确"未执行任何操作"——不能被误读为任务已完成。"""
    assert "未执行任何业务操作" in STATIC_FALLBACK_TEXT
    assert "已完成" not in STATIC_FALLBACK_TEXT
    assert "已提交" not in STATIC_FALLBACK_TEXT


def test_tool_scenario_uses_its_own_chain():
    """工具请求走独立链，不与对话链混用。"""
    cfg = ResilienceConfig(fallback_chain=("dialogue-a", "dialogue-b"), fallback_chain_tools=("tools-a",))
    assert resolve_chain_ids(cfg, need_tools=True) == ["tools-a"]
    assert resolve_chain_ids(cfg, need_tools=False) == ["dialogue-a", "dialogue-b"]


def test_empty_tool_chain_falls_back_to_main_chain():
    cfg = ResilienceConfig(fallback_chain=("a", "b"), fallback_chain_tools=())
    assert resolve_chain_ids(cfg, need_tools=True) == ["a", "b"]


def test_legacy_single_fallback_becomes_chain():
    cfg = ResilienceConfig(fallback_model=" old-model ", fallback_chain=())
    assert resolve_chain_ids(cfg, need_tools=False) == ["old-model"]


def test_chain_ids_are_deduplicated():
    cfg = ResilienceConfig(fallback_chain=("a", "a", "b"))
    assert resolve_chain_ids(cfg, need_tools=False) == ["a", "b"]


def test_capability_filter_excludes_non_tool_models_for_tool_requests():
    """带工具的请求绝不能切到不支持 function calling 的模型（它会编造工具结果）。"""
    settings = make_settings(
        chat={
            "vendors": {"v1": {"base_url": "http://x/v1", "api_key": ""}},
            "models": [
                {"id": "primary", "vendor": "v1", "model": "p", "label": "P"},
                {"id": "no-tools", "vendor": "v1", "model": "nt", "label": "NT", "supports_tools": False},
                {"id": "with-tools", "vendor": "v1", "model": "wt", "label": "WT"},
            ],
        }
    )
    registry = ModelRegistry(settings)
    primary = registry.resolve("primary")[0]
    cfg = ResilienceConfig(fallback_chain=("no-tools", "with-tools"))

    tool_candidates = build_candidates(
        registry=registry,
        settings=settings,
        cfg=cfg,
        primary_spec=primary,
        primary_id=primary.id,
        need_tools=True,
    )
    assert [c.key for c in tool_candidates] == ["with-tools"]

    dialogue_candidates = build_candidates(
        registry=registry,
        settings=settings,
        cfg=cfg,
        primary_spec=primary,
        primary_id=primary.id,
        need_tools=False,
    )
    assert [c.key for c in dialogue_candidates] == ["no-tools", "with-tools"]


def test_unknown_chain_id_is_skipped_not_fatal():
    """配置里写错/删掉的模型：跳过并告警，不能让降级链自己变成故障源。"""
    settings = make_settings(
        chat={
            "vendors": {"v1": {"base_url": "http://x/v1", "api_key": ""}},
            "models": [{"id": "primary", "vendor": "v1", "model": "p"}, {"id": "good", "vendor": "v1", "model": "g"}],
        }
    )
    registry = ModelRegistry(settings)
    primary = registry.resolve("primary")[0]
    candidates = build_candidates(
        registry=registry,
        settings=settings,
        cfg=ResilienceConfig(fallback_chain=("not-exist", "good")),
        primary_spec=primary,
        primary_id=primary.id,
        need_tools=False,
    )
    assert [c.key for c in candidates] == ["good"]


def test_primary_is_not_its_own_fallback():
    settings = make_settings(
        chat={
            "vendors": {"v1": {"base_url": "http://x/v1", "api_key": ""}},
            "models": [{"id": "primary", "vendor": "v1", "model": "p"}],
        }
    )
    registry = ModelRegistry(settings)
    primary = registry.resolve("primary")[0]
    candidates = build_candidates(
        registry=registry,
        settings=settings,
        cfg=ResilienceConfig(fallback_chain=("primary",)),
        primary_spec=primary,
        primary_id=primary.id,
        need_tools=False,
    )
    assert candidates == []


@pytest.mark.asyncio
async def test_stickiness_expires_and_respects_zero_ttl():
    stickiness.reset()
    stickiness.mark("s1", "glm-4-plus", 0.05)
    assert stickiness.get("s1") == "glm-4-plus"
    await asyncio.sleep(0.06)
    assert stickiness.get("s1") == "", "TTL 过期后必须回切主模型"

    stickiness.mark("s2", "glm-4-plus", 0)
    assert stickiness.get("s2") == "", "ttl=0 表示不粘"

    stickiness.mark("s3", "glm-4-plus", 60)
    stickiness.clear("s3")
    assert stickiness.get("s3") == ""
