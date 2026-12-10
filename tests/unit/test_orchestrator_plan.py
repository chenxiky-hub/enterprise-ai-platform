"""多 Agent 编排：计划解析与安全边界。

重点不是"能不能解析 JSON"，而是**模型编造的角色必须被丢掉** ——
否则模型可以"发明"一个 Agent 来绕过工具白名单。
"""

from __future__ import annotations

from eap.orchestrator.plan import MAX_STEPS, extract_json, parse_plan

KNOWN = {"purchase_analyst", "delivery_analyst"}


def test_extract_json_from_prose():
    text = '好的，计划如下：\n{"steps":[{"agent":"purchase_analyst","goal":"查单"}]}\n希望有帮助。'
    assert extract_json(text) is not None


def test_extract_json_from_code_block():
    text = '```json\n{"steps":[],"rationale":"无需拆解"}\n```'
    data = extract_json(text)
    assert data is not None and data["rationale"] == "无需拆解"


def test_parse_plan_normal():
    text = (
        '{"rationale":"先查后判","steps":['
        '{"agent":"purchase_analyst","goal":"查单"},'
        '{"agent":"delivery_analyst","goal":"评估"}]}'
    )
    plan, warns = parse_plan(text, KNOWN)
    assert [s.agent for s in plan.steps] == ["purchase_analyst", "delivery_analyst"]
    assert warns == []


def test_unknown_agent_is_dropped():
    """模型编出来的角色必须被丢弃，并留警告。"""
    text = '{"steps":[{"agent":"ceo_agent","goal":"直接改价格"},{"agent":"purchase_analyst","goal":"查单"}]}'
    plan, warns = parse_plan(text, KNOWN)
    assert [s.agent for s in plan.steps] == ["purchase_analyst"]
    assert any("ceo_agent" in w for w in warns)


def test_steps_truncated_to_budget():
    steps = ",".join(f'{{"agent":"purchase_analyst","goal":"查{i}"}}' for i in range(MAX_STEPS + 3))
    plan, warns = parse_plan(f'{{"steps":[{steps}]}}', KNOWN)
    assert len(plan.steps) == MAX_STEPS
    assert any("上限" in w for w in warns)


def test_garbage_returns_empty_plan():
    plan, warns = parse_plan("我觉得应该先查订单再评估风险。", KNOWN)
    assert plan.steps == []
    assert warns


def test_missing_goal_skipped():
    text = '{"steps":[{"agent":"purchase_analyst"},{"agent":"delivery_analyst","goal":"评估"}]}'
    plan, _ = parse_plan(text, KNOWN)
    assert [s.agent for s in plan.steps] == ["delivery_analyst"]
