"""钉钉换票的两种票据 + 登录即带权限。

这三条都是"少一次往返 / 少一次白等"的实现基础，退化会直接变成体验问题：
  * 码票据只能用一次（防重放）
  * 过期即失效（防长期挂着）
  * 登录响应自带 permissions（省掉一次 /me）
"""

from __future__ import annotations

import time

from eap.dingtalk import login as dtlogin


def test_code_ticket_is_single_use():
    t = dtlogin.new_code_ticket("code-abc")
    assert dtlogin.consume_code_ticket(t) == "code-abc"
    assert dtlogin.consume_code_ticket(t) == "", "同一票据不能用两次"


def test_code_ticket_expires(monkeypatch):
    t = dtlogin.new_code_ticket("code-xyz")
    monkeypatch.setattr(dtlogin, "TICKET_TTL_S", -1)
    t2 = dtlogin.new_code_ticket("code-late")
    time.sleep(0.01)
    assert dtlogin.consume_code_ticket(t2) == ""
    # 先发的那张仍在有效期内（TTL 在创建时写入）
    assert dtlogin.consume_code_ticket(t) == "code-abc".replace("abc", "xyz")


def test_code_ticket_is_not_a_user_ticket():
    """码票据不能被当成用户票据消费（两条通道不能串）。"""
    t = dtlogin.new_code_ticket("code-1")
    assert dtlogin.consume_login_ticket(t) == ""
    assert dtlogin.consume_code_ticket(t) == "code-1"
