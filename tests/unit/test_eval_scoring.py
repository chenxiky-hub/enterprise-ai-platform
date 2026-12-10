"""判分器单测：exact / contains / llm 三种判分与 JSON 解析。"""

from __future__ import annotations

from eap.evals.scoring import extract_judge_json, score, score_contains, score_exact, score_llm

# ---- exact ----


def test_exact_pass_and_fail():
    assert score_exact(" PO123 在途 ", "PO123 在途").passed
    r = score_exact("输出 A", "输出 B")
    assert not r.passed and "不一致" in r.reason


# ---- contains ----


def test_contains_all_keywords_hit():
    r = score_contains("单号 PO123 已在途，预计明天到", "PO123\n在途")
    assert r.passed and "全部命中" in r.reason


def test_contains_comma_separated_and_case_insensitive():
    r = score_contains("Result: CONFIRMED", "confirmed,result")
    assert r.passed


def test_contains_missing_keyword_reports_it():
    r = score_contains("只有关键词甲", "甲\n乙")
    assert not r.passed and "乙" in r.reason


def test_contains_empty_keywords_is_config_error():
    assert not score_contains("任意输出", "  \n ").passed


# ---- llm judge ----


def test_judge_json_plain_and_fenced():
    assert extract_judge_json('{"pass": true, "reason": "ok"}')["pass"] is True
    fenced = '```json\n{"pass": false, "reason": "缺要点"}\n```'
    assert extract_judge_json(fenced)["pass"] is False


def test_judge_json_garbage_returns_none():
    assert extract_judge_json("我觉得还行吧") is None


def test_score_llm_unparseable_fails_closed():
    r = score_llm("输出", "标准", "输入", "判定器抽风了")
    assert not r.passed and "无法解析" in r.reason


def test_score_llm_pass_and_fail():
    ok = score_llm("输出", "标准", "输入", '{"pass": true, "reason": "满足"}')
    bad = score_llm("输出", "标准", "输入", '{"pass": false, "reason": "缺单号"}')
    assert ok.passed and not bad.passed and "缺单号" in bad.reason


# ---- 分发 ----


def test_score_dispatch_unknown_scorer_fails():
    assert not score("x", "y", "regex").passed
