"""从模型当轮自述里提取"这一步为什么这么做"。

原则：**只记录模型真的说过的话，不编造理由。**
  模型没解释就留空，并如实标注"未自述"——编一条理由是审计里最坏的事，
  因为它看起来像证据。

提取规则：
  ① 去掉 Markdown 标记与多余空白
  ② 取第一句（到 。！？；换行 为止）
  ③ 超长截断到 120 字（RunStep.rationale 是 300，留足余量）
"""

from __future__ import annotations

import re

_MD = re.compile(r"[*_`>#]+")
_SENT = re.compile(r"[。！？；!?;\n]")


def first_sentence(text: str, limit: int = 120) -> str:
    if not text:
        return ""
    s = _MD.sub("", text).strip()
    if not s:
        return ""
    # 先按句子边界切（含换行），再压缩空白——
    # 顺序反了的话换行会先变成空格，"第一行\n第二行"就切不开
    m = _SENT.search(s)
    head = s[: m.start()] if m else s
    head = re.sub(r"\s+", " ", head).strip() or re.sub(r"\s+", " ", s).strip()
    return head[:limit]
