"""可观测性出口。所有服务共用，禁止各服务自己拼日志/追踪。"""

from eap.logging import configure_logging as setup_logging
from eap.observability.audit import emit_audit
from eap.observability.metrics import install_metrics
from eap.observability.middleware import RequestContextMiddleware, RequestIdMiddleware
from eap.observability.tracing import current_trace_id, outbound_headers, setup_tracing

__all__ = [
    "RequestContextMiddleware",
    "RequestIdMiddleware",
    "current_trace_id",
    "emit_audit",
    "install_metrics",
    "outbound_headers",
    "setup_logging",
    "setup_tracing",
]
