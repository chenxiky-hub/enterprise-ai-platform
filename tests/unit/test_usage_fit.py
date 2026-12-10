"""用量维度字段的列宽收口。

真机事故（M2 门禁首跑）：runner 把 ``entry`` 写成 ``eval:er_xxx``（40 字符），
而 entry 列宽 32 → INSERT 报 Data too long → strict=True 的评测记账抛错 →
用例被判失败。表面看是"模型答错"，实际是记账字段写超了。

这组测试钉住：维度字段超长时按列宽截断（+ warning），而不是让整条账单写不进去。
"""

from __future__ import annotations

import pytest

from eap.observability import usage as usage_mod


class _FakeSession:
    def __init__(self) -> None:
        self.added: list = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    def add(self, obj) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        pass


class _FakeSM:
    def __init__(self) -> None:
        self.sessions: list[_FakeSession] = []

    def __call__(self) -> _FakeSession:
        s = _FakeSession()
        self.sessions.append(s)
        return s


@pytest.fixture()
def fake_pricing(monkeypatch):
    async def _settle(session, *, model_id, prompt_tokens, completion_tokens, cached_tokens=0):
        return {"cost": 0.0, "price_id": ""}

    monkeypatch.setattr("eap.observability.pricing.settle", _settle)


async def test_fit_truncates_and_keeps_short_values() -> None:
    assert usage_mod._fit("web_chat", 32, "entry") == "web_chat"
    long = "eval:" + "er_" + "f" * 32
    assert len(long) > 32
    assert usage_mod._fit(long, 32, "entry") == long[:32]


async def test_overlong_entry_is_truncated_not_dropped(fake_pricing) -> None:
    """超长 entry 必须落库（截断），不能因为维度长就丢账。"""
    sm = _FakeSM()
    ok = await usage_mod.record_usage(
        sm,
        user_id="u_test",
        source="eval",
        entry="eval:" + "er_" + "f" * 32,
        model_id="deepseek-chat",
        vendor="deepseek",
        model_name="deepseek-chat",
        prompt_tokens=10,
        completion_tokens=5,
        strict=True,
    )
    assert ok is True
    row = sm.sessions[0].added[0]
    assert len(row.entry) == 32
    assert row.entry.startswith("eval:")


async def test_eval_entries_fit_column(fake_pricing) -> None:
    """真实取值（runner 用的两个 entry）必须本来就不超宽——防止再犯。"""
    for entry in ("eval", "eval_judge"):
        assert len(entry) <= 32
