"""Agent 工具循环：同参数去重 + 无进展检测。

这两条解决的是"看起来在努力、实际在烧钱"：
    · 模型重复调同一个 (tool, args) —— 结果一样，白花一次网络与时间
    · 连续两轮拿回完全相同的信息 —— 再试第三轮也是同样结果

钉住三条行为：
1. 同参数第二次调用不再打到网关（cached=true，网关计数不增）
2. 两轮结果完全相同时提前收尾（stop_reason=no_progress），不跑满轮次
3. 正常收敛时 stop_reason=answered，且 cached_hits=0
"""

from __future__ import annotations

from typing import Any

import pytest

from eap.chat.provider import Chunk
from eap.db.models import AgentDef
from eap.orchestrator.service import Orchestrator


class FakeProvider:
    """按脚本逐轮返回：每轮一个 tool_call，最后给一段文本。"""

    name = "fake"

    def __init__(self, rounds: list[list[Chunk]], final_text: str = "最终结论") -> None:
        self._rounds = rounds
        self._final = final_text
        self.calls = 0

    async def stream(self, *, messages: list[dict[str, Any]], model: str, tools: Any = None):
        # 有工具可用时按脚本走；被禁用工具（None）时直接给结论
        if tools is None:
            yield Chunk(kind="text", text=self._final)
            return
        if self.calls < len(self._rounds):
            for c in self._rounds[self.calls]:
                yield c
            self.calls += 1
            return
        yield Chunk(kind="text", text=self._final)


class FakeBox:
    """记录真实网关调用次数，返回固定结果。"""

    def __init__(self, payload: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._payload = payload or {"ok": True, "data": {"status": "全部开票"}}

    async def invoke(self, name: str, args: dict[str, Any], *a: Any, **kw: Any) -> dict[str, Any]:
        self.calls.append((name, args))
        return dict(self._payload)


def _agent(max_rounds: int = 3, tools: list[str] | None = None) -> AgentDef:
    return AgentDef(
        name="purchase_analyst",
        display_name="采购分析",
        role="executor",
        description="",
        system_prompt="你是业务助手",
        allowed_tools=str(tools or ["ifs.order_status"]).replace("'", '"'),
        max_rounds=max_rounds,
        enabled=True,
        published_version=1,
    )


def _tool_call(call_id: str = "c1") -> Chunk:
    return Chunk(kind="tool_call", tool_name="ifs.order_status", tool_args={"order_nos": ["PO1"]}, tool_call_id=call_id)


def _orch() -> Orchestrator:
    # _run_agent 只用到 _record_agent_usage（内部会 try/except），给 None 即可
    return Orchestrator(sm=None, settings=None)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_same_args_second_call_is_served_from_cache() -> None:
    provider = FakeProvider(rounds=[[_tool_call("c1")], [_tool_call("c2")]])
    box = FakeBox()
    orch = _orch()
    # 记账在 sm=None 时会抛错并被吞掉，不影响被测逻辑
    orch._record_agent_usage = _noop_usage  # type: ignore[method-assign]

    res = await orch._run_agent(
        provider=provider,
        model="m",
        box=box,
        specs=[{"name": "ifs.order_status", "description": "", "parameters": {}}],
        agent=_agent(),
        goal="查 PO1",
        task="查 PO1",
        evidence=[],
        authorization="",
        run_id="r1",
        session_id="s1",
    )

    assert len(box.calls) == 1, "同参数第二次必须命中缓存，不再打网关"
    assert res["cached_hits"] == 1
    assert [t["cached"] for t in res["tools"]] == [False, True]


@pytest.mark.asyncio
async def test_no_progress_stops_early() -> None:
    # 三轮都是同一个工具同一结果 → 第二轮就该判定无进展并收尾
    provider = FakeProvider(rounds=[[_tool_call("c1")], [_tool_call("c2")], [_tool_call("c3")]])
    box = FakeBox()
    orch = _orch()
    orch._record_agent_usage = _noop_usage  # type: ignore[method-assign]

    res = await orch._run_agent(
        provider=provider,
        model="m",
        box=box,
        specs=[{"name": "ifs.order_status", "description": "", "parameters": {}}],
        agent=_agent(max_rounds=3),
        goal="查 PO1",
        task="查 PO1",
        evidence=[],
        authorization="",
        run_id="r2",
        session_id="s1",
    )

    assert res["stop_reason"] == "no_progress", "两轮结果相同必须判定无进展"
    assert len(box.calls) == 1, "第二轮已命中缓存，不应再调网关"


@pytest.mark.asyncio
async def test_normal_answer_reports_answered() -> None:
    provider = FakeProvider(rounds=[], final_text="查到了：全部开票")
    box = FakeBox()
    orch = _orch()
    orch._record_agent_usage = _noop_usage  # type: ignore[method-assign]

    res = await orch._run_agent(
        provider=provider,
        model="m",
        box=box,
        specs=[],
        agent=_agent(tools=[]),  # 空数组 = 不限制，但 specs 为空 → 无工具可用
        goal="查 PO1",
        task="查 PO1",
        evidence=[],
        authorization="",
        run_id="r3",
        session_id="s1",
    )
    assert res["stop_reason"] == "answered"
    assert res["cached_hits"] == 0
    assert "全部开票" in res["text"]


async def _noop_usage(**kwargs: Any) -> None:
    return None
