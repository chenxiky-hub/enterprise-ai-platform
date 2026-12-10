"""工具可见性策略：默认不把工作流工具塞进普通对话。

钉住三条：

1. **默认拒绝 dify.***：查单号不该顺手调用"生成摘要/风险报告"（真机发生过，产出噪声）
2. **allow 优先于 deny**：人工确认要用的工具，不该被粗粒度前缀误伤
3. **配置读失败不阻断对话**：策略坏了最多退回默认，不能让聊天挂掉
"""

from __future__ import annotations

import json

from eap.chat.tool_policy import DEFAULT_POLICY, filter_specs, load_policy


def _specs(*names: str) -> list[dict]:
    return [{"name": n, "description": f"{n} 描述"} for n in names]


def test_default_policy_drops_workflow_tools() -> None:
    specs = _specs("ifs.order_status", "ifs.pickup_query", "kb.search", "dify.wf_a28bb1", "dify.wf_1203df")
    kept, dropped = filter_specs(specs, DEFAULT_POLICY)
    assert [s["name"] for s in kept] == ["ifs.order_status", "ifs.pickup_query", "kb.search"]
    assert dropped == ["dify.wf_a28bb1", "dify.wf_1203df"]


def test_allow_wins_over_deny() -> None:
    policy = {"deny_prefixes": ["dify."], "allow_prefixes": ["dify.wf_a28bb1"]}
    specs = _specs("dify.wf_a28bb1", "dify.wf_1203df")
    kept, dropped = filter_specs(specs, policy)
    assert [s["name"] for s in kept] == ["dify.wf_a28bb1"]
    assert dropped == ["dify.wf_1203df"]


def test_empty_policy_keeps_everything() -> None:
    specs = _specs("a.one", "b.two")
    kept, dropped = filter_specs(specs, {"deny_prefixes": [], "allow_prefixes": []})
    assert len(kept) == 2 and dropped == []


async def test_load_policy_falls_back_to_default_on_error() -> None:
    """配置读失败不能让聊天挂掉：退回默认策略。"""

    class BrokenSM:
        def __call__(self):
            raise RuntimeError("db down")

    policy = await load_policy(BrokenSM())  # type: ignore[arg-type]
    assert policy == DEFAULT_POLICY


async def test_load_policy_reads_db_row(monkeypatch) -> None:
    """有配置行就以配置行为准（库里改，立即生效，不用重启）。"""

    class Row:
        value = json.dumps({"deny_prefixes": [], "allow_prefixes": ["dify."], "note": "临时放开工作流"})

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, *args, **kwargs):
            class R:
                @staticmethod
                def scalars():
                    class S:
                        @staticmethod
                        def first():
                            return Row()

                    return S()

            return R()

    class SM:
        def __call__(self):
            return FakeSession()

    policy = await load_policy(SM())  # type: ignore[arg-type]
    assert policy["deny_prefixes"] == []
    assert policy["allow_prefixes"] == ["dify."]
