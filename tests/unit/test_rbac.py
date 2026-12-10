from __future__ import annotations

from eap.security.rbac import matches, tool_permission


def test_exact_match():
    assert matches({"tool:ifs.order_status:call"}, "tool:ifs.order_status:call")


def test_global_wildcard():
    assert matches({"*"}, "anything:at:all")


def test_domain_wildcard():
    assert matches({"tool:*"}, "tool:oms.refund:call")
    assert not matches({"tool:*"}, "admin:user:write")


def test_no_match():
    assert not matches({"tool:ifs.order_status:call"}, "tool:oms.refund:call")


def test_tool_permission_shape():
    assert tool_permission("ifs.order_status") == "tool:ifs.order_status:call"
