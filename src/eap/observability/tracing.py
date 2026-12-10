from __future__ import annotations

import logging

from opentelemetry import propagate, trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from eap.settings import Settings

log = logging.getLogger(__name__)
_initialized: set[str] = set()


def setup_tracing(settings: Settings, service_name: str) -> trace.Tracer:
    """幂等初始化。有 OTLP endpoint 就走 OTLP，否则 local 打 console。"""
    propagate.set_global_textmap(TraceContextTextMapPropagator())
    if service_name in _initialized:
        return trace.get_tracer(service_name)
    if not settings.otel.otlp_endpoint and settings.is_prod and not settings.otel.console:
        raise RuntimeError("生产环境必须配置 EAP_OTEL__OTLP_ENDPOINT，否则等于没有观测")

    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": service_name,
                "service.namespace": settings.otel.service_namespace,
                "deployment.environment": settings.environment,
            }
        )
    )
    if settings.otel.otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel.otlp_endpoint)))
        log.info("tracing -> OTLP %s", settings.otel.otlp_endpoint)
    elif settings.otel.console:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
        log.info("tracing -> console（仅开发）")
    trace.set_tracer_provider(provider)
    _initialized.add(service_name)
    return trace.get_tracer(service_name)


def current_trace_id() -> str:
    """当前链路的 traceId。

    优先取上下文里的值（由中间件从 `x-trace-id` 头继承或首次生成），
    其次取 OTEL span 的 trace id。这样跨服务的一跳才接得上：
    平台 → MCP 网关 → 适配器 全程同一个 traceId。
    """
    from eap.logging import trace_id_ctx

    ctx = trace_id_ctx.get()
    if ctx and ctx != "-":
        return ctx
    span_ctx = trace.get_current_span().get_span_context()
    return format(span_ctx.trace_id, "032x") if span_ctx and span_ctx.trace_id else ""


def outbound_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """W3C traceparent 注入，保证跨服务同一个 traceId。"""
    carrier: dict[str, str] = dict(extra or {})
    propagate.inject(carrier)
    return carrier
