"""统一应用工厂。

所有服务用同一个工厂装配，避免"每个服务一套中间件顺序"，这是生产环境最容易出偏差的地方。
装配顺序（由外到内）：错误处理 → 请求上下文 → 路由。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from sqlalchemy import text

from eap.db import build_engine, build_sessionmaker
from eap.errors import install_error_handlers
from eap.observability import (
    RequestContextMiddleware,
    install_metrics,
    setup_logging,
    setup_tracing,
)
from eap.observability.audit import register_sink
from eap.observability.audit_db import DbAuditSink
from eap.ratelimit import build_rate_limiter
from eap.security import TokenVerifier
from eap.settings import Settings, get_settings

log = logging.getLogger(__name__)


def create_service_app(
    *,
    service_name: str,
    title: str,
    settings: Settings | None = None,
    enable_db: bool = True,
    extra_lifespan: Callable[[FastAPI], AsyncIterator[None]] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    setup_logging("DEBUG" if settings.debug else "INFO", service=service_name)
    tracer = setup_tracing(settings, service_name)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log.info(
            "service started",
            extra={"extra_fields": {"service": service_name, "env": settings.environment, "contract": "1.0.0"}},
        )
        if settings.is_prod and settings.auth.mode == "disabled":
            raise RuntimeError("生产环境禁止关闭认证")
        if enable_db and settings.db.auto_create and not settings.is_prod:
            from eap.db import (
                Base,
                models,  # noqa: F401  确保模型已注册
            )

            async with app.state.engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            log.info("schema 已按模型创建（仅限非生产环境）")
        if enable_db:
            # 启动期就比对"库版本 vs 代码 head"：迁移没跑就重启，
            # 权限码会缺失，表现为"菜单在、按钮消失"且不报错。
            # allow_uninitialized 跟随 auto_create：本地 create_all 的库本来就没有 alembic_version。
            from eap.db.schema_guard import startup_check

            app.state.schema_status = await startup_check(
                app.state.engine,
                mode=settings.db.schema_check,
                allow_uninitialized=settings.db.auto_create,
                service=service_name,
            )
        if extra_lifespan is not None:
            # 服务级附加生命周期（如平台网关的告警评估循环）。
            # 兼容两种传入：裸异步生成器函数（工厂负责包 asynccontextmanager）
            # 或已装饰的 lifespan（调用即得上下文管理器）。曾有双重包装导致
            # 网关启动即崩（TypeError: not an async iterator），故这里显式判别。
            probe = extra_lifespan(app)
            if hasattr(probe, "__aenter__"):
                cm = probe  # 已是上下文管理器对象，直接用
            else:
                cm = asynccontextmanager(extra_lifespan)(app)
            async with cm:
                yield
        else:
            yield
        if hasattr(app.state, "engine"):
            await app.state.engine.dispose()
        log.info("service stopped", extra={"extra_fields": {"service": service_name}})

    app = FastAPI(
        title=title,
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if not settings.is_prod else None,
        redoc_url=None,
        openapi_url="/openapi.json" if not settings.is_prod else None,
    )

    app.state.settings = settings
    app.state.service_name = service_name
    app.state.rate_limiter = build_rate_limiter(settings)
    if settings.auth.mode != "disabled":
        app.state.token_verifier = TokenVerifier(settings.auth)

    if enable_db:
        app.state.engine = build_engine(settings)
        app.state.sessionmaker = build_sessionmaker(app.state.engine)
        # 审计必须真的落库：emit_audit 之前只打日志，audit_logs 里看不到 chat.turn
        register_sink(DbAuditSink(app.state.sessionmaker))

        # 弹性层（并发/熔断/重试/分级降级）绑定同一个 sessionmaker：
        # 参数存库、5 秒热生效，才能在"出事那一刻"改得动。
        # .env 只提供**默认值**（降级链、deadline、粘性 TTL），运行时以库为准。
        from eap.resilience import ResilienceConfig, init_resilience

        init_resilience(
            ResilienceConfig(
                fallback_chain=tuple(settings.chat.fallback_chain),
                fallback_chain_tools=tuple(settings.chat.fallback_chain_tools),
                fallback_deadline_s=settings.chat.fallback_deadline_s,
                sticky_ttl_s=settings.chat.sticky_ttl_s,
            ),
            app.state.sessionmaker,
        )

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        """存活探针：进程活着就返回 200。不查依赖，避免依赖抖动导致容器被重启。"""
        from eap import __version__

        return {
            "status": "ok",
            "service": service_name,
            "env": settings.environment,
            "version": __version__,
        }

    @app.get("/readyz", include_in_schema=False)
    async def readyz(response: Response) -> dict:
        """就绪探针：真探依赖。失败返回 503，让负载均衡把流量摘走。"""
        checks: dict[str, str] = {}
        ok = True
        if enable_db:
            try:
                async with app.state.engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                checks["db"] = "ok"
            except Exception as exc:
                checks["db"] = f"fail: {type(exc).__name__}"
                ok = False
            # schema 落后说明"代码已升级、库没跟上"，此时摘流量比硬扛好：
            # 请求能进来，但会撞 unknown column / 权限码缺失，错得更难查。
            if settings.db.schema_check != "off":
                from eap.db.schema_guard import check_schema

                status = await check_schema(app.state.engine, allow_uninitialized=settings.db.auto_create)
                checks["schema"] = status.state
                if not status.ok:
                    ok = False
        if not ok:
            response.status_code = 503
        return {"status": "ok" if ok else "degraded", "service": service_name, "checks": checks}

    app.add_middleware(RequestContextMiddleware, service=service_name, tracer=tracer)
    install_error_handlers(app)
    install_metrics(app)
    return app
