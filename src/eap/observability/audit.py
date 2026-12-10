from __future__ import annotations

import logging
from typing import Protocol

from opentelemetry import trace

from eap.contracts import AuditEvent
from eap.observability.metrics import AUDIT_WRITES

log = logging.getLogger("eap.audit")


class AuditSink(Protocol):
    async def write(self, event: AuditEvent) -> None: ...


_sink: AuditSink | None = None


def register_sink(sink: AuditSink | None) -> None:
    """生产把 sink 换成"写消息队列/审计库"，调用方不变。"""
    global _sink
    _sink = sink


def emit_audit(event: AuditEvent) -> None:
    """同步出口：先落日志与 span，异步落库由 sink 负责。审计链路不能因落库失败而阻断业务。"""
    payload = event.to_dict()
    span = trace.get_current_span()
    if span.is_recording():
        span.add_event("audit", payload)
    AUDIT_WRITES.labels(kind=event.kind, outcome=event.outcome).inc()
    log.info(payload.get("kind", "audit"), extra={"extra_fields": payload})
    if _sink is not None:
        import asyncio

        try:
            asyncio.get_running_loop().create_task(_sink.write(event))
        except RuntimeError:
            log.warning("无事件循环，审计仅落日志: %s", event.kind)
