"""脱敏回归测试。

背景：曾用"长度≥32 的随机串"做兜底脱敏，把 trace_id / run_id 也打成 `***`，
导致日志无法串联。本测试锁定"凭据打码、标识符保留"的边界。
"""

from __future__ import annotations

from eap.logging import redact

TRACE = "0123456789abcdef0123456789abcdef"
RUN = "fedcba9876543210fedcba9876543210"


def test_trace_and_run_id_are_preserved():
    out = redact({"trace_id": TRACE, "run_id": RUN, "request_id": "abc123"})
    assert out["trace_id"] == TRACE
    assert out["run_id"] == RUN
    assert out["request_id"] == "abc123"


def test_credentials_are_masked():
    out = redact(
        {
            "appSecret": "s47MvJSBKC",
            "app_secret": "x",
            "password": "Admin@12345",
            "authorization": "Bearer eyJhbGciOi",
            "api_key": "sk-live-123",
            "jwt_secret": "dev-secret",
            "server_code": "aBcDeFgHiJkLmNoP",
        }
    )
    assert all(v == "***" for v in out.values()), out


def test_nested_and_business_fields():
    out = redact(
        {
            "trace_id": TRACE,
            "detail": {"order_no": "PO202403210003", "password": "p", "scope": "warehouse=NB"},
        }
    )
    assert out["trace_id"] == TRACE
    assert out["detail"]["password"] == "***"
    assert out["detail"]["order_no"] == "PO202403210003"  # 业务单号要能查
    assert out["detail"]["scope"] == "warehouse=NB"


def test_depth_guard_does_not_explode():
    deep: dict = {}
    node = deep
    for _ in range(20):
        node["next"] = {}
        node = node["next"]
    assert redact(deep) is not None
