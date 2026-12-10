"""首因分类（error_class）——HLD 3.5。

三层定位（每层只回答一个问题，不允许混在一起看）：
- 治理异常：auth_denied / quota_exceeded          → 治理问题
- 执行异常：upstream_timeout / upstream_5xx / bad_args / tool_not_found
- 质量异常：empty_result / model_refused / loop_detected / degraded

没有 error_class，1 万条日志没法聚类；有了它，异常自动聚成 Top 5 问题。
分类规则刻意简单可解释：它是"聚类维度"，不是"智能判断"——
宁可粗一点，也不要一个没人说得清为什么的标签。
"""

from __future__ import annotations

# 首因分类全集（告警/聚合页的白名单校验用这个）
ERROR_CLASSES: tuple[str, ...] = (
    "auth_denied",
    "quota_exceeded",
    "upstream_timeout",
    "upstream_5xx",
    "bad_args",
    "tool_not_found",
    "empty_result",
    "model_refused",
    "loop_detected",
    "degraded",
    "other",
)

# error_code → 首因。子串匹配（错误码来自各厂商/工具，格式不一）
_CODE_HINTS: tuple[tuple[str, str], ...] = (
    ("timeout", "upstream_timeout"),
    ("timed_out", "upstream_timeout"),
    ("quota", "quota_exceeded"),
    ("insufficient", "quota_exceeded"),
    ("402", "quota_exceeded"),
    ("429", "quota_exceeded"),
    ("rate_limit", "quota_exceeded"),
    ("401", "auth_denied"),
    ("403", "auth_denied"),
    ("unauthorized", "auth_denied"),
    ("forbidden", "auth_denied"),
    ("invalid_request", "bad_args"),
    ("bad_args", "bad_args"),
    ("400", "bad_args"),
    ("422", "bad_args"),
    ("tool_not_found", "tool_not_found"),
    ("empty_result", "empty_result"),
    ("refused", "model_refused"),
    ("content_filter", "model_refused"),
    ("safety", "model_refused"),
    ("loop", "loop_detected"),
    ("502", "upstream_5xx"),
    ("503", "upstream_5xx"),
    ("504", "upstream_5xx"),
    ("500", "upstream_5xx"),
    ("5xx", "upstream_5xx"),
    ("degraded", "degraded"),
)


def classify_error(status: str, error_code: str = "") -> str:
    """从记账时的 status + error_code 推首因。

    返回空串表示"没有错误、无需分类"（ok 的行不该有标签，聚合时好区分）。
    """
    code = (error_code or "").strip().lower()
    if status in ("cancelled",):
        return ""  # 客户端主动断开不算故障：聚进错误 Top 会误导排查方向
    if status == "degraded":
        return "degraded"
    if status != "error":
        return ""
    if not code:
        return "other"
    for hint, cls in _CODE_HINTS:
        if hint in code:
            return cls
    return "other"
