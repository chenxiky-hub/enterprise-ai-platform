"""多 Agent 编排：计划与预算。

为什么计划用 JSON 而不是让模型自由发挥：
  计划是可审计对象 —— 谁拆的、拆成几步、每步交给谁，必须能落库回放。
  自由文本计划无法校验，也无法在越界时拦截。
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field

# 硬预算：多 Agent 很容易失控（无限拆解、互相追责），必须在代码里封顶
MAX_STEPS = 4
MAX_AGENT_ROUNDS = 2
MAX_TOTAL_SECONDS = 90.0


class PlanStep(BaseModel):
    agent: str = Field(min_length=1, max_length=64)
    goal: str = Field(min_length=2, max_length=500)


class Plan(BaseModel):
    steps: list[PlanStep] = Field(default_factory=list)
    rationale: str = ""


_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def extract_json(text: str) -> dict[str, Any] | None:
    """从模型输出里抠出 JSON。

    模型 100% 会加前后缀（"好的，计划如下："…），所以不能直接 json.loads。
    先试整段，再试代码块，最后试第一个 { 到最后一个 }。
    """
    raw = (text or "").strip()
    if not raw:
        return None
    for candidate in (raw, *(m.group(1) for m in _JSON_BLOCK.finditer(raw))):
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except ValueError:
            continue
    start, end = raw.find("{"), raw.rfind("}")
    if 0 <= start < end:
        try:
            data = json.loads(raw[start : end + 1])
            return data if isinstance(data, dict) else None
        except ValueError:
            return None
    return None


def parse_plan(text: str, known_agents: set[str]) -> tuple[Plan, list[str]]:
    """解析计划，并做白名单校验。

    未知 agent（模型编出来的）直接丢弃 —— 不能让模型"发明"一个不存在的角色，
    那等于绕过工具白名单。返回 (计划, 警告列表)。
    """
    warnings: list[str] = []
    data = extract_json(text)
    if not data:
        return Plan(), ["计划不是合法 JSON"]

    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list):
        return Plan(rationale=str(data.get("rationale") or "")), ["计划缺少 steps 数组"]

    steps: list[PlanStep] = []
    for item in raw_steps:
        if not isinstance(item, dict):
            continue
        agent = str(item.get("agent") or "").strip()
        goal = str(item.get("goal") or "").strip()
        if not agent or not goal:
            continue
        if agent not in known_agents:
            warnings.append(f"未知 agent：{agent}（已忽略）")
            continue
        # 完全重复的步骤直接丢弃：提示词再严也可能漏，代码要兜一层
        key = (agent, " ".join(goal.split())[:80].lower())
        if any((s.agent, " ".join(s.goal.split())[:80].lower()) == key for s in steps):
            warnings.append(f"丢弃重复步骤：@{agent} {goal[:30]}")
            continue
        steps.append(PlanStep(agent=agent, goal=goal[:500]))
        if len(steps) >= MAX_STEPS:
            warnings.append(f"步骤超过上限 {MAX_STEPS}，已截断")
            break

    return Plan(steps=steps, rationale=str(data.get("rationale") or "")[:500]), warnings
