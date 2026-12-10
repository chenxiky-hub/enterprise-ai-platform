"""Dify 应用目录：命名、schema 转换、同步的三条铁律。

铁律都是从真实故障里来的：
  1. **工具名必须 ASCII** —— 中文名直接当工具名，很多 MCP 客户端直接拒收
  2. **schema 必须转换** —— Dify 的 user_input_form 不是 JSON Schema，
     直接透出去模型会按自己的理解猜字段（实测猜出过 order_id，工作流要的是 po）
  3. **不能把一个应用的 Key 用到另一个应用上** —— App Key 是每个应用独立的，
     用错了会"点 A 实际跑 B"，而且没有任何报错
"""

from __future__ import annotations

from eap.dify_catalog import schema_from_parameters, slugify, tool_name_of


def test_slugify_ascii_and_chinese():
    assert slugify("purchase-summary", "abcdef123456") == "purchase-summary"
    assert slugify("Purchase Summary 2", "abcdef123456") == "purchase-summary-2"
    # 中文提取不出 ASCII → 用 app_id 前缀兜底，保证工具名 ASCII 安全
    slug = slugify("采购摘要", "abcdef123456")
    assert slug == "wf_abcdef"
    assert slug.isascii()


def test_tool_name_has_prefix():
    assert tool_name_of("采购摘要", "abcdef123456") == "dify.wf_abcdef"
    assert tool_name_of("stock-check", "abcdef123456") == "dify.stock-check"


def test_schema_from_dify_form():
    """Dify 的真实返回结构（textarea / select / number / required）。"""
    params = {
        "user_input_form": [
            {"text-input": {"variable": "po", "label": "采购订单号", "required": True}},
            {"paragraph": {"variable": "memo", "label": "备注", "required": False}},
            {
                "select": {
                    "variable": "level",
                    "label": "级别",
                    "required": False,
                    "options": [{"value": "high"}, {"value": "low"}],
                }
            },
            {"number": {"variable": "qty", "label": "数量", "required": False}},
        ]
    }
    schema = schema_from_parameters(params)
    assert schema["type"] == "object"
    assert schema["required"] == ["po"]
    assert schema["properties"]["po"]["type"] == "string"
    assert schema["properties"]["qty"]["type"] == "number"
    assert schema["properties"]["level"]["enum"] == ["high", "low"]
    # 描述里要带上 Dify 变量名，模型才知道键名该写什么
    assert "po" in schema["properties"]["po"]["description"]


def test_schema_empty_form():
    assert schema_from_parameters({}) == {"type": "object", "properties": {}, "required": []}
