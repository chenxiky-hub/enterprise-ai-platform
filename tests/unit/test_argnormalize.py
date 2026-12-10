"""工具参数规范化：整句里抠出规范单号。

真机事故：
    用户问「采购单 PO202609210019 到哪了」，模型把整句当作单号传给 IFS：
        order_nos = ["采购单 PO202609210019 到哪了"]
    IFS 对不存在的单号返回 200 + found=false，于是"工具成功、数据为空"，
    最后答案靠 Dify 工作流的无关话术填空 —— 看着像答案，其实是错的。

钉住四条：
1. 整句里能抠出单号 → 自动纠正（这是最常见的情况）
2. 抠不出来 → 抛错（让模型重试），而不是静默传空
3. 已规范的单号 → 原样返回，不产生变更说明
4. 未声明的工具/字段 → 一律不动（白名单，避免误伤别的参数）
"""

from __future__ import annotations

import pytest

from eap.chat.argnormalize import normalize_args


def test_extract_po_from_sentence() -> None:
    args, notes = normalize_args("ifs.order_status", {"order_nos": ["采购单 PO202609210019 到哪了"]})
    assert args["order_nos"] == ["PO202609210019"]
    assert notes and "PO202609210019" in notes[0]


def test_extract_from_each_item_in_list() -> None:
    args, _ = normalize_args(
        "ifs.pickup_query",
        {"po_codes": ["PO202609210019 到哪了", "帮我查 PO202610260005"]},
    )
    assert args["po_codes"] == ["PO202609210019", "PO202610260005"]


def test_already_clean_passes_through_without_noise() -> None:
    args, notes = normalize_args("ifs.order_status", {"order_nos": ["PO202609210019"]})
    assert args["order_nos"] == ["PO202609210019"]
    assert notes == []


def test_spaces_and_dashes_are_cleaned() -> None:
    args, _ = normalize_args("ifs.order_status", {"order_nos": ["PO 2026 0921-0019"]})
    assert args["order_nos"] == ["PO202609210019"]


def test_missing_doc_number_raises_with_actionable_message() -> None:
    """提取不到必须报错：静默传空会得到一个"看起来正常"的错误答案。"""
    with pytest.raises(ValueError, match="规范单号"):
        normalize_args("ifs.order_status", {"order_nos": ["帮我查一下这单"]})


def test_undeclared_tool_is_untouched() -> None:
    args, notes = normalize_args("kb.search", {"query": "采购单 PO202609210019 到哪了"})
    assert args["query"] == "采购单 PO202609210019 到哪了"
    assert notes == []


def test_non_string_items_are_kept() -> None:
    args, _ = normalize_args("ifs.order_status", {"order_nos": ["PO202609210019"], "limit": 5})
    assert args["limit"] == 5


def test_single_string_field_supported() -> None:
    """字段传成字符串（而非数组）时也要能处理，并且保持字符串形态。"""
    args, _ = normalize_args("ifs.order_status", {"order_nos": "查 PO202609210019"})
    assert args["order_nos"] == "PO202609210019"
