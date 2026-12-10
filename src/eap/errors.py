"""统一错误模型。

约定：
- 对外只暴露 code / message / details，绝不包含 traceback、SQL、内部路径。
- 每个错误都有稳定错误码，前端与监控按 code 聚合，不看 message 文案。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class ErrorCode(StrEnum):
    INVALID_REQUEST = "INVALID_REQUEST"
    CONTRACT_VIOLATION = "CONTRACT_VIOLATION"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    RATE_LIMITED = "RATE_LIMITED"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    TOOL_NOT_ALLOWED = "TOOL_NOT_ALLOWED"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    INTERNAL = "INTERNAL"


class AppError(Exception):
    """所有可预期错误的基类。"""

    code: ErrorCode = ErrorCode.INTERNAL
    http_status: int = 500

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_body(self, request_id: str = "") -> dict[str, Any]:
        return {
            "error": {"code": self.code.value, "message": self.message, "details": self.details},
            "request_id": request_id,
        }


class InvalidRequest(AppError):
    code = ErrorCode.INVALID_REQUEST
    http_status = 400


class ContractViolation(AppError):
    code = ErrorCode.CONTRACT_VIOLATION
    http_status = 422


class Unauthenticated(AppError):
    code = ErrorCode.UNAUTHENTICATED
    http_status = 401


class Forbidden(AppError):
    code = ErrorCode.FORBIDDEN
    http_status = 403


class NotFound(AppError):
    code = ErrorCode.NOT_FOUND
    http_status = 404


class Conflict(AppError):
    code = ErrorCode.CONFLICT
    http_status = 409


class RateLimited(AppError):
    code = ErrorCode.RATE_LIMITED
    http_status = 429

    def __init__(self, message: str = "请求过于频繁", *, retry_after_s: float = 1.0, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.retry_after_s = retry_after_s


class QuotaExceeded(AppError):
    """用量配额用尽：不是系统错误，是可预期的业务拒绝。

    用 429 而不是 403：客户端（Claude Code / Cline）看到 429 会退避重试，
    看到 403 会当成"权限不对"直接停。语义上它是"当前周期额度用完"。
    """

    code = ErrorCode.QUOTA_EXCEEDED
    http_status = 429


class ToolNotAllowed(AppError):
    code = ErrorCode.TOOL_NOT_ALLOWED
    http_status = 403


class UpstreamUnavailable(AppError):
    code = ErrorCode.UPSTREAM_UNAVAILABLE
    http_status = 503


class UpstreamError(AppError):
    code = ErrorCode.UPSTREAM_ERROR
    http_status = 502


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or request.headers.get("x-request-id", "")


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        headers = {}
        if isinstance(exc, RateLimited):
            headers["Retry-After"] = str(int(max(1, exc.retry_after_s)))
        return JSONResponse(exc.to_body(_request_id(request)), status_code=exc.http_status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()[:5]
        err = validation_error(errors)
        err.details = {"errors": errors}
        return JSONResponse(err.to_body(_request_id(request)), status_code=err.http_status)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # 不泄露内部信息；完整堆栈由日志记录
        err = AppError("服务内部错误")
        return JSONResponse(err.to_body(_request_id(request)), status_code=500)


def validation_error(details: list[dict]):
    """把 pydantic 的字段级错误翻译成一句人能看懂的话。

    只回"请求参数不合法"等于没说：用户不知道该改哪个字段（真机上就是因为
    session_id 传了 null，界面只显示"请求参数不合法"，排查全靠猜）。
    """
    first = (details or [{}])[0]
    loc = [str(x) for x in (first.get("loc") or []) if x not in ("body", "query", "path")]
    field = ".".join(loc) or "请求体"
    msg = first.get("msg") or "格式不正确"
    return ContractViolation(f"请求参数不合法：{field} {msg}")
