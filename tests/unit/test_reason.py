"""理由提取：只记录模型真说过的话。

证据链第 ⑤ 段最容易做假——"补一个理由"看起来像证据，实际是编的。
所以这里的规则是：**提取，不生成**；模型没解释就留空。
"""

from __future__ import annotations

from eap.orchestrator.reason import first_sentence


def test_takes_first_sentence():
    text = "我先查一下这个订单的当前状态。然后再看供应商的交付记录。"
    assert first_sentence(text) == "我先查一下这个订单的当前状态"


def test_strips_markdown_noise():
    text = "**查询**：`PO2024` 的审批状态。"
    assert first_sentence(text) == "查询：PO2024 的审批状态"


def test_handles_newlines_and_blank():
    assert first_sentence("\n\n  ") == ""
    assert first_sentence("") == ""
    assert first_sentence("第一行\n第二行") == "第一行"


def test_truncates_long_text():
    text = "这是一句非常长的话" * 40
    out = first_sentence(text, limit=50)
    assert len(out) == 50


def test_no_fabrication_when_model_silent():
    """模型没解释时必须是空字符串——不能编。"""
    assert first_sentence("") == ""
    assert first_sentence("   ") == ""
