"""判分器：把"Agent 的输出对不对"变成一个可计算的布尔值。

三种判分器，按用例的 scorer 字段路由：
  * exact    期望全文匹配（去首尾空白后全等）——事实型答案，如工号、金额
  * contains 关键词全部命中（expected 每行一个关键词，大小写不敏感）——
             最常用的冒烟判分：不要求逐字复述，但要点必须在
  * llm      LLM 判定：expected 是自然语言判定标准，判定模型按标准打分——
             适合"解释得清楚吗""有没有泄漏敏感信息"这类没有标准答案的用例

LLM 判定解析失败按**不通过**处理：评测宁可误杀（人工复核），不能把
"判定器自己坏了"伪装成"用例通过了"。
"""

from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(slots=True)
class ScoreResult:
    """单用例判分结果。passed 是结论；reason 给人看（进报告明细）。"""

    passed: bool
    reason: str


def _normalize(text: str) -> str:
    return (text or "").strip()


def score_exact(output: str, expected: str) -> ScoreResult:
    ok = _normalize(output) == _normalize(expected)
    if ok:
        return ScoreResult(passed=True, reason="输出与期望全文一致")
    return ScoreResult(
        passed=False,
        reason=(
            f"输出与期望不一致。期望 {_normalize(expected)[:120] or '(空)'}，"
            f"实际 {_normalize(output)[:120] or '(空)'}"
        ),
    )


def score_contains(output: str, expected: str) -> ScoreResult:
    """expected 每行一个关键词（支持逗号分隔），全部命中才算过。"""
    keywords = [
        kw.strip()
        for kw in (expected or "").replace("，", "\n").replace(",", "\n").splitlines()
        if kw.strip()
    ]
    if not keywords:
        return ScoreResult(passed=False, reason="用例配置错误：contains 判分器没有关键词")
    haystack = (_normalize(output) or "").lower()
    missing = [kw for kw in keywords if kw.lower() not in haystack]
    if not missing:
        return ScoreResult(passed=True, reason=f"关键词全部命中（{len(keywords)} 个）")
    return ScoreResult(passed=False, reason=f"缺少关键词：{'、'.join(missing[:5])}")


def extract_judge_json(text: str) -> dict | None:
    """从判定模型输出里抠出 JSON。宽容处理：模型可能带 markdown 代码围栏。"""
    s = (text or "").strip()
    # 去掉 ```json ... ``` 围栏
    if s.startswith("```"):
        s = s.strip("`")
        if s.lower().startswith("json"):
            s = s[4:]
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(s[start : end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


JUDGE_PROMPT = """你是评测判定器。判断【模型输出】是否满足【判定标准】。

【用户输入】
{input}

【判定标准】
{expected}

【模型输出】
{output}

只输出一个 JSON 对象，不要输出其他内容：
{{"pass": true 或 false, "reason": "一句话判定理由（中文）"}}"""


def score_llm(output: str, expected: str, case_input: str, judge_reply: str) -> ScoreResult:
    """judge_reply 是判定模型对 JUDGE_PROMPT 的回答，这里只负责解析。"""
    obj = extract_judge_json(judge_reply)
    if obj is None:
        return ScoreResult(
            passed=False,
            reason=(
                "LLM 判定输出无法解析为 JSON（判定器故障，按不通过处理）。"
                f"原始输出前 120 字：{(judge_reply or '')[:120]}"
            ),
        )
    passed = bool(obj.get("pass") is True or obj.get("pass") == "true")
    reason = str(obj.get("reason") or "")[:200]
    return ScoreResult(passed=passed, reason=f"LLM 判定{'通过' if passed else '不通过'}：{reason}")


def score(output: str, expected: str, scorer: str, case_input: str = "", judge_reply: str = "") -> ScoreResult:
    if scorer == "exact":
        return score_exact(output, expected)
    if scorer == "contains":
        return score_contains(output, expected)
    if scorer == "llm":
        return score_llm(output, expected, case_input, judge_reply)
    return ScoreResult(passed=False, reason=f"用例配置错误：未知判分器 {scorer!r}")
