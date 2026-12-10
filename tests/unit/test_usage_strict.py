"""用量记账的"不允许没有"约束。

真机事故：编排里的模型调用因为 vendor 字段超长，INSERT 失败，
而 record_usage 的 try/except 把异常吞了 —— 界面一切正常，账单里没有这笔。
用户的要求很明确：**历史可以删，新生成的不允许没有**。

这组测试钉住三条：
1. 正常路径返回 True（调用方能判断是否落库）
2. strict=True 时写失败必须抛异常（编排据此让节点失败，而不是假装成功）
3. strict=False 时保持"不影响对话"，但返回 False 让调用方可观测
"""

from __future__ import annotations

import pytest

from eap.observability import usage as usage_mod


@pytest.fixture()
def no_db(monkeypatch):
    """让 record_usage 在建表/写库阶段直接失败，模拟"记账写不进去"。"""

    class Boom:
        def __call__(self, *a, **kw):
            raise RuntimeError("模拟：字段超长")

    monkeypatch.setattr(usage_mod, "settle", Boom(), raising=False)


async def _call(strict: bool) -> bool:
    return await usage_mod.record_usage(
        None,  # sm 不会真的被用到：settle 已先炸
        user_id="u_test",
        source="flow",
        entry="node:check",
        model_id="m",
        vendor="v",
        model_name="m",
        prompt_tokens=1,
        completion_tokens=1,
        strict=strict,
    )


# 正常路径（返回 True）不在这里测：单测环境是内存 SQLite、没有业务表，
# 真实落库由 scripts/check_flow_usage.py 巡检 + 真机运行验证。


async def test_strict_raises_when_write_fails(no_db) -> None:
    """编排路径：记账失败必须抛错，让节点失败、运行变 partial/failed。"""
    with pytest.raises(RuntimeError, match="用量记账失败"):
        await _call(strict=True)


async def test_non_strict_returns_false_when_write_fails(no_db) -> None:
    """对话路径：不抛错（不能因为记账失败就不给用户答案），但返回 False。"""
    assert await _call(strict=False) is False
