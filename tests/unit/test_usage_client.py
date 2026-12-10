"""客户端归因：UA 优先，Key 名兜底。

为什么必须有这层兜底：
  Dify 的 LLM 插件走 OpenAI SDK，UA 是 `OpenAI/Python x.y.z`，
  和"某个同事自己写脚本"完全一样。只看 UA 的话，Dify 会被记成
  openai_sdk 或 unknown —— 用量页上就分不出"是 Dify 在烧钱"还是"有人在调试"。
Key 的名字是我们自己起的，`dify-internal` 这个名字本身就是最可靠的信号。
"""

from __future__ import annotations

from eap.observability.usage import client_from_key, client_label, detect_client


def test_ua_hints():
    assert detect_client("claude-cli/1.0") == "claude_code"
    assert detect_client("Cursor/0.42") == "cursor"
    assert detect_client("OpenAI/Python 1.40.0") == "openai_sdk"
    assert detect_client("") == "unknown"


def test_key_name_fallback():
    assert client_from_key("dify-internal") == "dify"
    assert client_from_key("my-claude-code") == "claude_code"
    assert client_from_key("cursor-laptop") == "cursor"
    assert client_from_key("本地开发测试") == ""


def test_explicit_header_wins():
    # 客户端可以自带 x-eap-client，优先级最高
    assert detect_client("Cursor/0.42", "my-script") == "my-script"


def test_labels_are_human_readable():
    assert client_label("claude_code") == "Claude Code"
    assert client_label("dify") == "Dify"
    assert client_label("openai_sdk") == "OpenAI SDK（Dify 等）"
    assert client_label("") == "网页对话"
    # 没登记过的代码原样返回，不吞掉信息
    assert client_label("some_new_client") == "some_new_client"
