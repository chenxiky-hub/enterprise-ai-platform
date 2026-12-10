"""compare 节点与 verdict 汇总：把判定从模型手里拿回来。

背景（真机教训）：
    同一份 IFS 数据，模型两次给出相反的"一致/不一致"。数值是否对得上是**事实判断**，
    必须由代码做；模型只负责把结论写成话。这组测试钉住这个边界。

四条不变量：
1. compare 的数值运算（含 add/sub/max/min）必须确定
2. eq/ne 保留原始类型（found 是布尔、状态是字符串，不能一律转数字）
3. verdict 汇总：任一规则不通过 → 不一致；有规则没跑成 → 无法判定（不是默认一致）
4. "按条件跳过"（gated）不算失败，不能把正常流程判成无法判定
"""

from __future__ import annotations

import asyncio

from eap.flows.executors import compare_executor, join_executor
from eap.flows.runner import FlowRunner, RunContext


def _ctx() -> RunContext:
    return RunContext(run_id="fr_x", trace_id="t", user_id="u")


def _run(coro):
    return asyncio.run(coro)


UPSTREAM = {
    "pick": {"data": [{"order_qty": 1740, "cancel_qty": 0}]},
    "recv": {"received_total": 0, "count": 0},
    "st": {"data": [{"status": "待接收", "found": True}]},
}


def test_compare_numeric_with_sub_expression() -> None:
    node = {
        "id": "r_over",
        "type": "compare",
        "name": "规则C",
        "config": {
            "left": "$recv.received_total",
            "op": "lte",
            "right": {"sub": ["$pick.data.0.order_qty", "$pick.data.0.cancel_qty"]},
        },
    }
    out = _run(compare_executor(node, UPSTREAM, {}, _ctx()))
    assert out["left"] == 0.0 and out["right"] == 1740.0
    assert out["ok"] is True
    assert out["verdict"] == "一致"


def test_compare_detects_overshoot() -> None:
    up = {"pick": {"data": [{"order_qty": 100, "cancel_qty": 0}]}, "recv": {"received_total": 120}}
    node = {
        "id": "r",
        "type": "compare",
        "config": {
            "left": "$recv.received_total",
            "op": "lte",
            "right": {"sub": ["$pick.data.0.order_qty", "$pick.data.0.cancel_qty"]},
            "fail_verdict": "不一致",
        },
    }
    out = _run(compare_executor(node, up, {}, _ctx()))
    assert out["ok"] is False and out["verdict"] == "不一致" and out["delta"] == 20.0


def test_compare_eq_keeps_boolean_type() -> None:
    """found 是布尔：转数字会变成 1 vs True 的隐式比较，容易埋坑。"""
    node = {"id": "r_found", "type": "compare", "config": {"left": "$st.data.0.found", "op": "eq", "right": True}}
    out = _run(compare_executor(node, UPSTREAM, {}, _ctx()))
    assert out["left"] is True and out["ok"] is True

    missing = {"st": {"data": [{"status": "x", "found": False}]}}
    bad = _run(compare_executor(node, missing, {}, _ctx()))
    assert bad["left"] is False and bad["ok"] is False


def test_join_verdict_all_pass() -> None:
    up = {"a": {"ok": True, "verdict": "一致"}, "b": {"ok": True, "verdict": "一致"}}
    node = {"id": "j", "type": "join", "config": {"mode": "verdict"}}
    out = _run(join_executor(node, up, {}, _ctx()))
    assert out["verdict"] == "一致" and out["ok"] is True and out["failed"] == []


def test_join_verdict_fails_when_any_rule_fails() -> None:
    up = {"a": {"ok": True}, "b": {"ok": False, "rule": "规则C", "left": 120, "right": 100, "op": "lte"}}
    node = {"id": "j", "type": "join", "config": {"mode": "verdict"}}
    out = _run(join_executor(node, up, {}, _ctx()))
    assert out["verdict"] == "不一致" and out["ok"] is False
    assert out["failed"][0]["rule"] == "规则C"


def test_join_verdict_undetermined_when_check_did_not_run() -> None:
    """有规则没跑成 → 无法判定。默认成"一致"是最危险的错误。"""
    up = {"a": {"ok": True}, "b": {"__status__": "failed", "__error__": "工具执行失败"}}
    node = {"id": "j", "type": "join", "config": {"mode": "verdict"}}
    out = _run(join_executor(node, up, {}, _ctx()))
    assert out["verdict"] == "无法判定" and out["ok"] is False
    assert "b(failed)" in out["reason"]


async def test_gated_nodes_do_not_poison_verdict() -> None:
    """按边条件跳过的节点（例如"未完成就不做欠收检查"）不能算失败。"""

    async def cond(node, upstream, run_input, ctx):
        return {"branch": "false"}

    async def cmp_ok(node, upstream, run_input, ctx):
        return {"ok": True, "verdict": "一致", "rule": node["id"]}

    spec = {
        "nodes": [
            {"id": "c", "type": "condition"},
            {"id": "r_under", "type": "compare"},
            {"id": "r_over", "type": "compare"},
            {"id": "j", "type": "join", "config": {"mode": "verdict"}},
        ],
        "edges": [
            {"source": "c", "target": "r_under", "when": "true"},
            {"source": "c", "target": "r_over", "when": "false"},
            {"source": "r_under", "target": "j", "when": "always"},
            {"source": "r_over", "target": "j", "when": "always"},
        ],
    }
    runner = FlowRunner({"condition": cond, "compare": cmp_ok, "join": join_executor})
    res = await runner.run(spec, {}, _ctx())
    by_id = {s.node_id: s for s in res.steps}
    assert by_id["r_under"].status == "gated"
    assert by_id["j"].output["verdict"] == "一致", "正常跳过不该把结论拖成无法判定"
    assert res.counts()["skipped_count"] == 1


def test_agg_sum_over_all_rows() -> None:
    """按整单汇总：一个采购单常有上百行，只取第 1 行去比"整单实收"必然算错。

    真机事故：PO202609210019 有 106 行、应发 4938、实收 4233，
    旧配置取第 1 行订量 36 去比 4233 → 判成"超收"（假不一致）。
    """
    up = {
        "pick": {"data": [{"order_qty": 36, "cancel_qty": 0}, {"order_qty": 67, "cancel_qty": 0}]},
        "recv": {"received_total": 50},
    }
    node = {
        "id": "r_over",
        "type": "compare",
        "config": {
            "left": "$recv.received_total",
            "op": "lte",
            "right": {
                "sub": [
                    {"agg": {"ref": "$pick.data", "field": "order_qty", "op": "sum"}},
                    {"agg": {"ref": "$pick.data", "field": "cancel_qty", "op": "sum"}},
                ]
            },
        },
    }
    out = _run(compare_executor(node, up, {}, _ctx()))
    assert out["right"] == 103.0, "应发必须是整单汇总（36+67），不是第一行"
    assert out["ok"] is True


def test_agg_handles_empty_and_missing_fields() -> None:
    node = {
        "id": "r",
        "type": "compare",
        "config": {"left": {"agg": {"ref": "$pick.data", "field": "order_qty"}}, "op": "eq", "right": 0},
    }
    assert _run(compare_executor(node, {"pick": {"data": []}}, {}, _ctx()))["ok"] is True
    assert _run(compare_executor(node, {}, {}, _ctx()))["ok"] is True  # ref 缺失按 0
