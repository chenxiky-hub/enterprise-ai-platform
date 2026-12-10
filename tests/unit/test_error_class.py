"""首因分类器：规则刻意简单可解释，测试锁住口径防漂移。"""

import pytest

from eap.observability.error_class import ERROR_CLASSES, classify_error


@pytest.mark.parametrize(
    ("status", "code", "want"),
    [
        ("ok", "", ""),  # 成功行不该有标签
        ("cancelled", "", ""),  # 客户端主动断开不算故障
        ("degraded", "", "degraded"),
        ("error", "", "other"),
        ("error", "UPSTREAM_TIMEOUT", "upstream_timeout"),
        ("error", "upstream_5xx", "upstream_5xx"),
        ("error", "HTTP_502_BAD_GATEWAY", "upstream_5xx"),
        ("error", "RATE_LIMIT_EXCEEDED", "quota_exceeded"),
        ("error", "401_UNAUTHORIZED", "auth_denied"),
        ("error", "INVALID_REQUEST_PARAMS", "bad_args"),
        ("error", "TOOL_NOT_FOUND", "tool_not_found"),
        ("error", "EMPTY_RESULT", "empty_result"),
        ("error", "MODEL_REFUSED_CONTENT", "model_refused"),
        ("error", "LOOP_DETECTED", "loop_detected"),
        ("error", "SOMETHING_WEIRD", "other"),
        # ok 行即使带 code 也不分类（分类只服务异常聚类）
        ("ok", "upstream_5xx", ""),
    ],
)
def test_classify_error(status: str, code: str, want: str) -> None:
    assert classify_error(status, code) == want


def test_error_classes_whitelist_covers_all_outputs() -> None:
    """分类器所有可能的返回值都必须在白名单里（聚合/告警校验用）。"""
    statuses = ["ok", "error", "degraded", "cancelled"]
    codes = [
        "",
        "upstream_5xx",
        "TIMEOUT",
        "QUOTA",
        "401",
        "INVALID",
        "TOOL_NOT_FOUND",
        "EMPTY_RESULT",
        "REFUSED",
        "LOOP",
        "UNKNOWN_XYZ",
    ]
    for s in statuses:
        for c in codes:
            assert classify_error(s, c) in ERROR_CLASSES or classify_error(s, c) == ""
