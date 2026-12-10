"""行级核对（match 节点）：按货品对齐，查超收 / 错发 / 欠收。

为什么需要它：
    总量法只能回答"整单收够没有"。一个 106 行的采购单，
    "A 货多发 50、B 货少发 50"总量完全对得上——错发查不出来。
    真实需求（IFS 订单核对）要求能指出"哪个货品多了/少了/根本没发"。

四种差异的成败口径不同（这是业务判断，不是技术细节）：
    over    超收 → 不一致（几乎总是错）
    extra   错发 → 不一致（应发清单里没有这个货品）
    under   欠收 → 默认不判不一致（部分接收是常态，由状态规则配合判断）
    missing 完全未收 → under 的一种，报告里单独标记
"""

from __future__ import annotations

import asyncio

from eap.flows.executors import match_executor
from eap.flows.runner import RunContext


def _ctx() -> RunContext:
    return RunContext(run_id="fr_x", trace_id="t", user_id="u")


def _run(coro):
    return asyncio.run(coro)


def _node(**cfg) -> dict:
    base = {
        "left": {
            "ref": "$pick.data",
            "key": "goods_code",
            "value": "order_qty",
            "minus": "cancel_qty",
            "label": "goods_name",
        },
        "right": {"ref": "$recv.data", "key": "goods_code", "value": "received_qty", "minus": "return_qty"},
        "fail_on_under": False,
        "fail_on_extra": True,
    }
    base.update(cfg)
    return {"id": "r_lines", "type": "match", "name": "行级核对", "config": base}


UPSTREAM_OK = {
    "pick": {
        "data": [
            {"goods_code": "A", "goods_name": "货A", "order_qty": 10, "cancel_qty": 0},
            {"goods_code": "B", "goods_name": "货B", "order_qty": 5, "cancel_qty": 0},
        ]
    },
    "recv": {
        "data": [
            {"goods_code": "A", "received_qty": 10, "return_qty": 0},
            {"goods_code": "B", "received_qty": 5, "return_qty": 0},
        ]
    },
}


def test_all_lines_match() -> None:
    out = _run(match_executor(_node(), UPSTREAM_OK, {}, _ctx()))
    assert out["ok"] is True and out["verdict"] == "一致"
    assert out["summary"]["ok_lines"] == 2 and out["summary"]["under"] == 0


def test_under_is_reported_but_not_failing_by_default() -> None:
    """部分接收是常态：欠收要报出来，但默认不判不一致。"""
    up = {
        "pick": {"data": [{"goods_code": "A", "order_qty": 10, "cancel_qty": 0}]},
        "recv": {"data": [{"goods_code": "A", "received_qty": 4, "return_qty": 0}]},
    }
    out = _run(match_executor(_node(), up, {}, _ctx()))
    assert out["ok"] is True
    assert out["summary"]["under"] == 1
    assert out["under"][0]["delta"] == -6.0


def test_under_fails_when_configured() -> None:
    up = {
        "pick": {"data": [{"goods_code": "A", "order_qty": 10, "cancel_qty": 0}]},
        "recv": {"data": [{"goods_code": "A", "received_qty": 4, "return_qty": 0}]},
    }
    out = _run(match_executor(_node(fail_on_under=True), up, {}, _ctx()))
    assert out["ok"] is False and out["verdict"] == "不一致"


def test_over_receipt_fails() -> None:
    up = {
        "pick": {"data": [{"goods_code": "A", "goods_name": "货A", "order_qty": 10, "cancel_qty": 0}]},
        "recv": {"data": [{"goods_code": "A", "received_qty": 12, "return_qty": 0}]},
    }
    out = _run(match_executor(_node(), up, {}, _ctx()))
    assert out["ok"] is False
    assert out["over"][0]["delta"] == 2.0 and out["over"][0]["label"] == "货A"


def test_wrong_goods_detected_as_extra() -> None:
    """错发：收货里有、应发清单里没有的货品 —— 总量法完全查不出这个。"""
    up = {
        "pick": {
            "data": [
                {"goods_code": "A", "order_qty": 10, "cancel_qty": 0},
                {"goods_code": "B", "order_qty": 5, "cancel_qty": 0},
            ]
        },
        "recv": {
            "data": [
                {"goods_code": "A", "received_qty": 10, "return_qty": 0},
                {"goods_code": "B", "received_qty": 5, "return_qty": 0},
                {"goods_code": "Z", "received_qty": 3, "return_qty": 0},
            ]
        },
    }
    out = _run(match_executor(_node(), up, {}, _ctx()))
    assert out["ok"] is False
    assert out["extra"][0]["key"] == "Z"
    # 总量上"多收 3"，逐行才看得出是多了一个不该有的货品
    assert out["summary"]["got_total"] == 18.0 and out["summary"]["need_total"] == 15.0


def test_missing_line_marked() -> None:
    up = {
        "pick": {"data": [{"goods_code": "A", "order_qty": 10, "cancel_qty": 0}]},
        "recv": {"data": []},
    }
    out = _run(match_executor(_node(), up, {}, _ctx()))
    assert out["under"][0]["missing"] is True


def test_cancel_and_return_are_net_off() -> None:
    """取消量要从应发里扣，退货量要从实收里扣。"""
    up = {
        "pick": {"data": [{"goods_code": "A", "order_qty": 10, "cancel_qty": 4}]},
        "recv": {"data": [{"goods_code": "A", "received_qty": 8, "return_qty": 2}]},
    }
    out = _run(match_executor(_node(), up, {}, _ctx()))
    assert out["ok"] is True, out
    assert out["summary"]["need_total"] == 6.0 and out["summary"]["got_total"] == 6.0


def test_multi_row_same_goods_aggregated() -> None:
    """同一货品多行（多个批次）要累加，不能只取一行。"""
    up = {
        "pick": {
            "data": [
                {"goods_code": "A", "order_qty": 6, "cancel_qty": 0},
                {"goods_code": "A", "order_qty": 4, "cancel_qty": 0},
            ]
        },
        "recv": {
            "data": [
                {"goods_code": "A", "received_qty": 5, "return_qty": 0},
                {"goods_code": "A", "received_qty": 5, "return_qty": 0},
            ]
        },
    }
    out = _run(match_executor(_node(), up, {}, _ctx()))
    assert out["ok"] is True and out["summary"]["need_total"] == 10.0
