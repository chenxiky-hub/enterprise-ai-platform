"""结构化日志 + 敏感信息脱敏。

要点：
- 一行一条 JSON，便于 Loki/ES 直接吃
- request_id / trace_id 自动带上（由中间件写入 contextvar）
- appSecret / api_key / password / authorization 等键一律脱敏
"""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from typing import Any

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
trace_id_ctx: ContextVar[str] = ContextVar("trace_id", default="-")

SENSITIVE_KEYS = {
    "appsecret",
    "app_secret",
    "secret",
    "password",
    "passwd",
    "token",
    "access_token",
    "authorization",
    "api_key",
    "apikey",
    "cookie",
    "set-cookie",
    "jwt_secret",
    "client_secret",
    "private_key",
    "server_code",
}
# 这些键是"标识符"，不是凭据：长度也像随机串，但必须原样保留，否则追踪链断掉
SAFE_KEYS = {
    "trace_id",
    "span_id",
    "parent_span_id",
    "request_id",
    "run_id",
    "session_id",
    "user_id",
    "actor",
    "subject",
    "order_no",
    "proposal_id",
    "jti",
}
_MASK = "***"


def redact(obj: Any, _depth: int = 0) -> Any:
    """递归脱敏。**按键名判定**，不做长度启发式。

    曾经的教训：用"长度≥32 的随机串"当兜底规则，把 trace_id / run_id 也打成了 `***`，
    等于把追踪链自杀。凭据与标识符必须分开对待，而唯一可靠的判据是键名。
    """
    if _depth > 6:
        return "..."
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            key = str(k).lower()
            if key in SAFE_KEYS:
                out[k] = v
            elif key in SENSITIVE_KEYS:
                out[k] = _MASK
            else:
                out[k] = redact(v, _depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(v, _depth + 1) for v in obj[:50]]
    return obj


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": round(record.created, 3),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": request_id_ctx.get(),
            "trace_id": trace_id_ctx.get(),
            "service": getattr(record, "service", None),
        }
        for key in ("run_id", "tool", "event", "duration_ms", "user_id", "error_code"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        for k, v in getattr(record, "extra_fields", {}).items():
            payload[k] = redact(v)
        return json.dumps({k: v for k, v in payload.items() if v is not None}, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO", *, service: str = "", json_mode: bool = True) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if json_mode else logging.Formatter("%(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())

    class _ServiceFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            record.service = service
            return True

    root.addFilter(_ServiceFilter())
