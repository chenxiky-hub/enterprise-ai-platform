from __future__ import annotations

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

REQUESTS = Counter("eap_requests_total", "HTTP 请求数", ["service", "method", "path", "status"])
LATENCY = Histogram(
    "eap_request_duration_seconds",
    "HTTP 请求耗时",
    ["service", "path"],
    buckets=(0.01, 0.05, 0.1, 0.3, 0.5, 1, 3, 5, 10, 30),
)
TOOL_CALLS = Counter("eap_tool_calls_total", "工具调用数", ["service", "tool", "outcome"])
AUDIT_WRITES = Counter("eap_audit_events_total", "审计事件数", ["kind", "outcome"])
LLM_CALLS = Counter("eap_llm_calls_total", "模型调用数", ["alias", "outcome"])
EVAL_RUNS = Counter("eap_eval_runs_total", "已完成并持久化的评测运行数", ["status"])
EVAL_CASES = Counter("eap_eval_cases_total", "评测用例结果数", ["outcome"])
EVAL_DURATION = Histogram("eap_eval_duration_seconds", "评测运行耗时", ["status"])


def install_metrics(app: FastAPI, path: str = "/metrics") -> None:
    @app.get(path, include_in_schema=False)
    def _metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# ---- 弹性层（并发/熔断/重试/降级）----
# 这几项是"平台还活着吗"的先行指标：熔断次数突增 = 上游出问题，比错误率更早可见。
LLM_RETRY = Counter("eap_llm_retry_total", "模型调用重试次数", ["vendor"])
LLM_BREAKER_OPEN = Counter("eap_llm_breaker_open_total", "熔断触发/短路次数", ["vendor"])
LLM_DEGRADED = Counter("eap_llm_degraded_total", "降级到备用模型的次数", ["vendor"])
LLM_QUEUE_WAIT = Histogram(
    "eap_llm_queue_wait_seconds",
    "模型调用排队等待时间",
    ["vendor"],
    buckets=(0.01, 0.05, 0.1, 0.5, 1, 2, 5, 10, 30),
)
