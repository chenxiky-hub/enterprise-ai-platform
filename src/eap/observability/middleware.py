"""请求上下文中间件：request_id / traceId / 访问日志 / 指标 / 响应头。

用纯 ASGI 实现而非 BaseHTTPMiddleware，避免流式响应与背景任务被包一层。
"""

from __future__ import annotations

import logging
import time
import uuid

from opentelemetry.trace import SpanKind
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from eap.logging import request_id_ctx, trace_id_ctx
from eap.observability.metrics import LATENCY, REQUESTS
from eap.observability.tracing import current_trace_id

access_log = logging.getLogger("eap.access")


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, *, service: str, tracer=None) -> None:
        self.app = app
        self.service = service
        self.tracer = tracer

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        rid = headers.get("x-request-id") or uuid.uuid4().hex[:16]
        scope.setdefault("state", {})
        scope["state"]["request_id"] = rid

        from opentelemetry.propagate import extract

        parent = extract(dict(headers))
        tracer = self.tracer
        method, path = scope.get("method", ""), scope.get("path", "")

        async def _run() -> None:
            status = {"code": 500}
            started = time.perf_counter()

            async def send_wrapper(message: Message) -> None:
                if message["type"] == "http.response.start":
                    status["code"] = message["status"]
                    raw = list(message.get("headers") or [])
                    raw.append((b"x-request-id", rid.encode()))
                    raw.append((b"x-trace-id", current_trace_id().encode()))
                    message["headers"] = raw
                await send(message)

            token_r = request_id_ctx.set(rid)
            # 上游已经给了 traceId（平台→MCP 网关、网关→适配器）就沿用，
            # 否则这一跳会在链路里长出一条断头路。
            token_t = trace_id_ctx.set(headers.get("x-trace-id") or current_trace_id() or uuid.uuid4().hex)
            try:
                await self.app(scope, receive, send_wrapper)
            finally:
                elapsed = time.perf_counter() - started
                REQUESTS.labels(service=self.service, method=method, path=path, status=str(status["code"])).inc()
                LATENCY.labels(service=self.service, path=path).observe(elapsed)
                access_log.info(
                    "http_request",
                    extra={
                        "extra_fields": {
                            "method": method,
                            "path": path,
                            "status": status["code"],
                            "duration_ms": round(elapsed * 1000, 1),
                        }
                    },
                )
                request_id_ctx.reset(token_r)
                trace_id_ctx.reset(token_t)

        if tracer is None:
            await _run()
            return
        with tracer.start_as_current_span(f"{method} {path}", context=parent, kind=SpanKind.SERVER) as span:
            span.set_attribute("http.method", method)
            span.set_attribute("http.route", path)
            scope["state"]["trace_id"] = current_trace_id()
            await _run()


# 兼容 P0 命名
RequestIdMiddleware = RequestContextMiddleware
