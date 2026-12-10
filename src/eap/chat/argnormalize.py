"""工具参数规范化：在平台层把"整句"变成"规范单号"，而不是指望模型自觉。

真机事故（2026-11-03）：
    用户问「采购单 PO202609210019 到哪了」，模型把**整句话**当成单号传给工具：
        ifs.order_status   order_nos = ["采购单 PO202609210019 到哪了"]
        ifs.pickup_query   po_codes  = ["采购单 PO202609210019 到哪了"]
    IFS 对这种"不存在的单号"返回 found=false / count=0（HTTP 200），
    于是工具"成功"、数据为空，模型又拿 Dify 工作流的无关话术填空 → 答案看起来像那么回事，其实是错的。

三条设计决定：
1. **在工具边界修，不在提示词里求**。提示词只能提高概率，规范化能保证结果。
2. **只对声明过的工具/字段生效**。全局替换参数会误伤别的工具（比如把某个备注里的编号改掉）。
3. **提取不到就报错，不要静默传空**。让模型看到"参数不规范，请提取 PO+数字"，
   它才有机会自我修正；静默失败只会得到一个看似正常的错误答案。
"""

from __future__ import annotations

import re
from typing import Any

# 采购单/请购单号：PO/PR + 6~24 位数字（IFS 实际形如 PO202609210019）
_DOC_TOKEN = re.compile(r"\b((?:PO|PR)\s*\d[\d\s-]{5,24})\b", re.IGNORECASE)

# 只有这些工具的这些字段需要规范化：白名单比"猜字段名"安全
NORMALIZE_FIELDS: dict[str, dict[str, str]] = {
    "ifs.order_status": {"order_nos": "po"},
    "ifs.pickup_query": {"po_codes": "po"},
    "ifs.pickup_receive_query": {"po_codes": "po"},
}


def _clean(raw: str) -> str:
    """把 "PO 2026 0921 0019" 这类带空格/横线的写法归一。"""
    return re.sub(r"[\s-]", "", raw).upper()


def _extract_po(text: str) -> str:
    match = _DOC_TOKEN.search(text)
    return _clean(match.group(1)) if match else ""


def normalize_args(tool_name: str, args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """返回 (规范化后的参数, 变更说明)。提取不到规范单号时抛 ValueError。

    变更说明会写进 trace：让"平台改过参数"这件事可见，而不是悄悄替换。
    """
    spec = NORMALIZE_FIELDS.get(tool_name)
    if not spec:
        return args, []

    out = dict(args)
    notes: list[str] = []

    for field, kind in spec.items():
        if field not in out:
            continue
        value = out[field]
        single = not isinstance(value, list)
        items = [value] if single else list(value)
        cleaned: list[Any] = []

        for item in items:
            if not isinstance(item, str):
                cleaned.append(item)
                continue
            token = _extract_po(item) if kind == "po" else ""
            if not token:
                raise ValueError(
                    f"参数 {field} 里没有规范单号（应形如 PO202609210019）。"
                    f"你传入的是：{item!r}。请从用户输入中提取单号后再调用，不要把整句传进来。"
                )
            if token != item.strip():
                notes.append(f"{field}: {item!r} → {token}")
            cleaned.append(token)

        out[field] = cleaned[0] if single else cleaned

    return out, notes
