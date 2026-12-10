"""平台网关：浏览器的唯一入口。

职责：
- 认证（Bearer 令牌）
- 会话与对话（SSE 流式）
- 生产环境下同源托管前端静态资源（web/dist），避免 CORS 与跨域 cookie 问题

后续会在这里挂上编排层与 MCP Gateway 的入口；本期只开 chat + sessions 两条契约。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from eap.app_factory import create_service_app
from eap.chat.events import EVENT_VERSION
from eap.chat.service import ChatService
from eap.db import get_session
from eap.feishu import LOGIN_COOKIE
from eap.observability import current_trace_id
from eap.security import Identity, get_identity
from eap.security.api_keys import looks_like_api_key
from eap.settings import Settings, get_settings

SERVICE = "platform-gateway"
log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1")


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    session_id: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=32)


class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=128)


def _svc(request: Request) -> ChatService:
    return request.app.state.chat_service


# 允许透传给认证服务的请求头（白名单，不做无脑全透）
_FORWARD_HEADERS = {"authorization", "content-type", "x-request-id", "x-eap-user-id", "x-eap-session-id"}
# 注意必须包含 location：认证服务的 3xx（钉钉扫码回调）靠它跳转，
# 少这一项浏览器会拿到"302 但不知道去哪"，表现为白屏
_PASS_HEADERS = {"content-type", "cache-control", "x-request-id", "location", "set-cookie"}
_AUTH_PASS_HEADERS = _PASS_HEADERS | {"retry-after", "www-authenticate", "referrer-policy"}
# 透传 Host 与 X-Forwarded-*：下游服务要据此拼"浏览器能访问的公网/内网地址"
# （钉钉扫码回调后要 302 回前端，跳错地址就白屏）
_FORWARD_HINT = {"host", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-for", "x-forwarded-port"}


@router.api_route("/auth/{path:path}", methods=["GET", "POST", "PATCH", "DELETE"])
async def proxy_auth(path: str, request: Request) -> Response:
    """把 /v1/auth/* 反代到认证服务。

    为什么放在网关：浏览器只应认识一个源（避免 CORS），而认证是独立部署单元。
    这也是"平台网关"的职责边界——它对浏览器收敛入口，对内部分发。
    """
    settings: Settings = request.app.state.settings
    target = f"{settings.urls.auth.rstrip('/')}/v1/auth/{path}"
    headers = {k: v for k, v in request.headers.items() if k.lower() in (_FORWARD_HEADERS | _FORWARD_HINT)}
    if path in {"feishu/callback", "feishu/exchange"}:
        state = request.cookies.get(LOGIN_COOKIE, "")
        if len(state) <= 128 and state.isascii() and state.replace("-", "").replace("_", "").isalnum():
            headers["cookie"] = f"{LOGIN_COOKIE}={state}"
    body = await request.body()
    method = request.method
    params = dict(request.query_params)
    payload = None
    if method == "GET" and path == "feishu/callback":
        # HTTPX logs request URLs; keep the Feishu code and state out of internal query strings.
        method = "POST"
        code, state = params.get("code", ""), params.get("state", "")
        payload = {"code": code, "state": state} if len(code) <= 512 and len(state) <= 128 else {}
        headers["content-type"] = "application/json"
        params = {}

    try:
        # These are internal service-to-service requests, including login credentials.
        async with httpx.AsyncClient(timeout=settings.upstream_timeout_s, trust_env=False) as http:
            upstream = await http.request(
                method,
                target,
                content=(body or None) if payload is None else None,
                json=payload,
                headers=headers,
                params=params,
            )
    except httpx.HTTPError as exc:
        log.warning("认证服务不可达: %s", type(exc).__name__)
        from eap.errors import UpstreamUnavailable

        raise UpstreamUnavailable("认证服务不可用") from exc

    # 必须放行 location：钉钉扫码回调是 302，没有 Location 浏览器会白屏
    passthrough = {k: v for k, v in upstream.headers.items() if k.lower() in _AUTH_PASS_HEADERS}
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type"),
        headers=passthrough,
    )


@router.api_route("/mcp/{path:path}", methods=["GET", "POST", "PATCH", "DELETE"])
async def proxy_mcp(path: str, request: Request) -> Response:
    """MCP 网关反代（广场浏览、工具试用）。

    同源是硬要求：浏览器只认 :9000，token 不跨域；
    而工具调用必须带用户令牌去做工具级鉴权，所以只能由网关透传。
    """
    settings: Settings = request.app.state.settings
    target = f"{settings.urls.mcp.rstrip('/')}/v1/mcp/{path}"
    headers = {k: v for k, v in request.headers.items() if k.lower() in (_FORWARD_HEADERS | _FORWARD_HINT)}
    body = await request.body()

    try:
        async with httpx.AsyncClient(timeout=settings.upstream_timeout_s, trust_env=False) as http:
            upstream = await http.request(
                request.method, target, content=body or None, headers=headers, params=dict(request.query_params)
            )
    except httpx.HTTPError as exc:
        log.warning("MCP 网关不可达: %s", type(exc).__name__)
        from eap.errors import UpstreamUnavailable

        raise UpstreamUnavailable("MCP 网关不可用") from exc

    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type"),
    )


@router.api_route("/admin/mcp/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy_admin_mcp(path: str, request: Request) -> Response:
    """管理端发布/测试 MCP 服务：反代到 MCP 网关（9002）。"""
    settings = request.app.state.settings
    headers = {k: v for k, v in request.headers.items() if k.lower() in (_FORWARD_HEADERS | _FORWARD_HINT)}
    body = await request.body()
    async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
        resp = await client.request(
            request.method,
            f"{settings.urls.mcp}/v1/admin/mcp/{path}",
            content=body or None,
            headers=headers,
            params=dict(request.query_params),
        )
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        headers={k: v for k, v in resp.headers.items() if k.lower() in _PASS_HEADERS},
    )


@router.api_route("/tools", methods=["GET"])
@router.api_route("/tools/{path:path}", methods=["GET", "POST"])
async def proxy_tools(request: Request, path: str = "") -> Response:
    """工具列表与调用反代到 MCP 网关（广场"试用"用）。"""
    settings: Settings = request.app.state.settings
    # 列表接口是 /v1/tools（无尾斜杠）；拼成 /v1/tools/ 会被 FastAPI 判 404
    suffix = f"/{path}" if path else ""
    target = f"{settings.urls.mcp.rstrip('/')}/v1/tools{suffix}"
    headers = {k: v for k, v in request.headers.items() if k.lower() in (_FORWARD_HEADERS | _FORWARD_HINT)}
    body = await request.body()

    try:
        async with httpx.AsyncClient(timeout=settings.upstream_timeout_s, trust_env=False) as http:
            upstream = await http.request(
                request.method, target, content=body or None, headers=headers, params=dict(request.query_params)
            )
    except httpx.HTTPError as exc:
        from eap.errors import UpstreamUnavailable

        raise UpstreamUnavailable("MCP 网关不可用") from exc

    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type"),
    )


@router.get("/chat/contract")
def chat_contract() -> dict:
    """给前端用的契约自描述。前端类型应由此生成或对照校验，而不是手抄。"""
    return {
        "event_version": EVENT_VERSION,
        "transport": "text/event-stream",
        "endpoint": "POST /v1/chat",
        "events": {
            "message_start": {
                "session_id": "str",
                "run_id": "str",
                "model": "str",
                "provider": "gateway|replay",
                "title": "str",
            },
            "reasoning_delta": {"text": "str", "index": "int"},
            "text_delta": {"text": "str"},
            "tool_call": {"tool": "str", "args": "object", "status": "running"},
            "tool_result": {"tool": "str", "ok": "bool", "data": "any", "elapsed_ms": "number"},
            "search_result": {"query": "str", "items": "array"},
            "done": {"message": "str", "elapsed_ms": "number", "usage": "object", "provider": "str"},
            "error": {"code": "str", "message": "str"},
        },
        "order": ["message_start", "(reasoning_delta)*", "(text_delta)*", "(tool_call -> tool_result)*", "done"],
    }


@router.get("/models")
async def list_models(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """模型清单。

    同一个路径要服务两种客户端：
      * 内部前端（JWT）→ 平台目录结构（按厂商分组、默认项）
      * 员工本地工具（``sk-eap-`` key）→ **OpenAI 标准格式**，否则 Cursor/Cline 直接不认
    所以按 token 形态分流，而不是开两个路径。
    """
    from eap.chat.registry import get_registry

    registry = await get_registry(request)
    auth = request.headers.get("authorization", "")

    if looks_like_api_key(auth):
        from eap.platform_gateway.openai_compat import openai_models_payload
        from eap.security.api_keys import resolve_key

        ki = await resolve_key(session, auth)
        return await openai_models_payload(session, ki, registry)

    await get_identity(request)  # 非 API key 时仍按 JWT 鉴权，保持原有行为
    items = registry.catalog()
    return {
        "default": registry.default_id,
        "count": len(items),
        "vendors": sorted({i["vendor"] for i in items}),
        "items": items,
        # 厂商已配但还没加模型时为 True，前端据此提示"去模型设置添加"
        "needs_setup": len(items) == 0,
    }


class TaskIn(BaseModel):
    task: str = Field(min_length=2, max_length=4000, description="要完成的事情，一句话说清目标")
    # 前端"新会话/默认模型"时传的是 null，不是 ""；写成 str 会直接 422（真机上出现过）
    model: str | None = Field(default=None, max_length=64)
    session_id: str | None = Field(default=None, max_length=64)


@router.api_route(
    "/v1/{rest:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    include_in_schema=False,
)
async def doubled_v1(rest: str) -> JSONResponse:
    """`/v1/v1/...` —— base_url 里多写了 /v1。

    OpenAI 与 Anthropic 的 base_url 约定不同：
      * OpenAI 客户端：base_url 要带 /v1（它自己拼 /chat/completions）
      * Anthropic 客户端（Claude Code）：base_url 不带 /v1（它自己拼 /v1/messages）

    多了 /v1 时客户端会拼成 /v1/v1/messages。默认行为是 404/405，
    对使用者毫无提示——这里直接告诉他怎么改。
    """
    return JSONResponse(
        status_code=400,
        content={
            "type": "error",
            "error": {
                "type": "invalid_request_error",
                "code": "BASE_URL_HAS_V1",
                "message": (
                    f"请求路径是 /v1/{rest}，说明 base_url 里多写了 /v1。"
                    "Anthropic 客户端（Claude Code）会自己拼 /v1/messages，"
                    "所以 ANTHROPIC_BASE_URL 应填 http://<主机>:9000 （不要 /v1）；"
                    "OpenAI 客户端（Cursor/Cline）才需要填到 /v1。"
                ),
            },
        },
    )


@router.post("/tasks")
async def run_task(
    body: TaskIn,
    request: Request,
    identity: Identity = Depends(get_identity),
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    """多 Agent 协同完成一件事：拆解 → 分工执行 → 复核 → 汇总。

    与 /v1/chat 的区别：chat 是"回一句话"，tasks 是"把一件事做完"。
    子 Agent 全部沿用调用人的令牌，权限不放大；每步都落 runs / run_steps。
    """
    from eap.chat.registry import get_registry
    from eap.orchestrator import Orchestrator
    from eap.platform_gateway.subscriptions import ensure_subscribed

    registry = await get_registry(request)
    model = registry.resolve(body.model or registry.default_id)[0].id
    await ensure_subscribed(session, identity, model)

    orch = Orchestrator(request.app.state.sessionmaker, request.app.state.settings)
    trace_id = current_trace_id()
    authorization = request.headers.get("authorization", "")

    async def event_stream() -> AsyncIterator[str]:
        async for ev in orch.stream(
            task=body.task,
            authorization=authorization,
            user_id=identity.user_id,
            session_id=body.session_id,
            model=model,
            trace_id=trace_id,
        ):
            yield ev.to_sse()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.get("/agents")
async def list_agents(request: Request, identity: Identity = Depends(get_identity)) -> dict:
    """当前可参与协同的 Agent（供前端展示"谁在干活"）。"""
    from sqlalchemy import select

    from eap.db.models import AgentDef

    session: AsyncSession = request.app.state.sessionmaker()
    try:
        rows = (await session.execute(select(AgentDef).where(AgentDef.enabled.is_(True)))).scalars().all()
        items = [
            {"name": r.name, "display_name": r.display_name, "role": r.role, "description": r.description}
            for r in sorted(rows, key=lambda x: (x.sort_order, x.name))
        ]
    finally:
        await session.close()
    return {"count": len(items), "items": items}


@router.post("/chat")
async def chat(
    body: ChatIn,
    request: Request,
    identity: Identity = Depends(get_identity),
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    svc = _svc(request)

    # 先做可失败的前置校验，让客户端拿到正确的 HTTP 状态码，而不是 200 里包一个 error 事件。
    # 模型合法性由目录判定（id 或 alias 均可），未知模型返回 400 + 可选列表。
    from eap.chat.registry import get_registry

    registry = await get_registry(request)
    model = registry.resolve(body.model or registry.default_id)[0].id

    # 订阅闸门：没有开通（且不是超管）就不能用这个模型。
    # 放在这里而不是编排层内，是为了让客户端拿到 403，而不是 200 里包一个 error 事件。
    from eap.platform_gateway.subscriptions import ensure_subscribed

    await ensure_subscribed(session, identity, model)

    if body.session_id:
        await svc.get_session(identity.user_id, body.session_id)  # 不存在→404，非本人→403

    trace_id = current_trace_id()

    async def event_stream() -> AsyncIterator[str]:
        async for ev in svc.stream(
            user_id=identity.user_id,
            session_id=body.session_id,
            content=body.message,
            model=model,
            registry=registry,
            trace_id=trace_id,
            # 透传用户令牌：MCP 网关要用它做工具级鉴权与数据范围判定
            authorization=request.headers.get("authorization", ""),
        ):
            yield ev.to_sse()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # 关键：关掉 nginx 缓冲，否则流式被攒成一次性返回
        },
    )


@router.get("/sessions")
async def list_sessions(
    request: Request, limit: int = Query(default=50, ge=1, le=200), identity: Identity = Depends(get_identity)
) -> dict:
    items = await _svc(request).list_sessions(identity.user_id, limit=limit)
    return {"count": len(items), "items": items}


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, request: Request, identity: Identity = Depends(get_identity)) -> dict:
    return await _svc(request).get_session(identity.user_id, session_id)


@router.get("/sessions/{session_id}/messages")
async def list_messages(session_id: str, request: Request, identity: Identity = Depends(get_identity)) -> dict:
    items = await _svc(request).list_messages(identity.user_id, session_id)
    return {"count": len(items), "items": items}


@router.patch("/sessions/{session_id}")
async def rename_session(
    session_id: str, body: RenameIn, request: Request, identity: Identity = Depends(get_identity)
) -> dict:
    return await _svc(request).rename_session(identity.user_id, session_id, body.title)


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, request: Request, identity: Identity = Depends(get_identity)) -> dict:
    await _svc(request).delete_session(identity.user_id, session_id)
    return {"ok": True}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    async def _alert_engine(app: FastAPI) -> AsyncIterator[None]:
        # 注意：必须是裸异步生成器函数，工厂里会包 asynccontextmanager；
        # 这里再装饰一层会出现"双重包装"，启动直接 TypeError。
        # 告警评估循环只跑在平台网关里：单机部署下网关本来就唯一，
        # 另开进程反而多一种"引擎没起来"的可能。
        task = None
        if settings.alert.enabled:
            from eap.alerts.engine import start_loop

            task = start_loop(app.state.sessionmaker)
        try:
            yield
        finally:
            if task is not None:
                task.cancel()

    app = create_service_app(
        service_name=SERVICE,
        title="Enterprise AI Platform · Gateway",
        settings=settings,
        extra_lifespan=_alert_engine,
    )

    from eap.chat.registry import init_state

    # 模型目录支持"数据库配置 > .env 配置"，首次访问时装配并缓存
    init_state(app)
    app.state.chat_service = ChatService(app.state.sessionmaker, settings)

    from eap.platform_gateway.admin_models import router as admin_models_router
    from eap.platform_gateway.approvals_api import router as approvals_router
    from eap.platform_gateway.apps_api import router as apps_router
    from eap.platform_gateway.catalog_api import router as catalog_router
    from eap.platform_gateway.feedback_api import router as feedback_router
    from eap.platform_gateway.flows_api import router as flows_router
    from eap.platform_gateway.keys_api import router as keys_router
    from eap.platform_gateway.openai_compat import router as oai_router
    from eap.platform_gateway.otlp_api import router as otlp_router
    from eap.platform_gateway.skills import router as skills_router
    from eap.platform_gateway.subscriptions import router as subs_router
    from eap.platform_gateway.traces_api import router as traces_router
    from eap.platform_gateway.usage_api import router as usage_router

    app.include_router(router)
    app.include_router(admin_models_router)
    app.include_router(approvals_router)  # 模型设置（厂商/Key/目录）
    app.include_router(skills_router)  # 技能广场
    app.include_router(subs_router)  # 模型订阅与审批
    app.include_router(usage_router)
    app.include_router(traces_router)  # 链路追踪
    app.include_router(otlp_router)  # OTLP 接收（Dify 等外部系统的 span）
    from eap.platform_gateway.dify_api import router as dify_catalog_router

    app.include_router(dify_catalog_router)  # Dify 应用目录（一个工作流一个工具）
    app.include_router(keys_router)  # 虚拟 API Key 管理
    from eap.platform_gateway.agents_api import router as agents_router

    app.include_router(agents_router)  # 多 Agent 角色管理
    app.include_router(oai_router)  # OpenAI 兼容入口（员工本地工具）
    from eap.platform_gateway.anthropic_compat import router as anth_router

    app.include_router(anth_router)  # Anthropic 兼容入口（Claude Code 等）
    from eap.platform_gateway.quotas_api import router as quota_router

    app.include_router(quota_router)  # 配额与成本告警
    from eap.platform_gateway.cost_api import router as cost_router

    app.include_router(cost_router)  # 成本账单（按部门/Agent/入口/模型）
    from eap.platform_gateway.dingtalk_api import router as dt_router

    app.include_router(dt_router)  # 钉钉通讯录同步与扫码登录
    from eap.platform_gateway.feishu_api import router as feishu_router

    app.include_router(feishu_router)
    from eap.platform_gateway.rbac_api import router as rbac_router

    app.include_router(rbac_router)  # 用户/角色/权限管理
    from eap.platform_gateway.pricing_api import router as pricing_router

    app.include_router(pricing_router)  # 单价与金额归因

    from eap.platform_gateway.kb_api import router as kb_router

    app.include_router(kb_router)  # 知识库：库管理 / 文档入库 / 检索
    app.include_router(feedback_router)  # 回答反馈 + 检索质量度量
    app.include_router(apps_router)  # 应用注册（B 路线：密钥/配额/计费按 app 归因）
    app.include_router(catalog_router)  # 能力目录（/v1/catalog）：有什么能调、什么版本
    app.include_router(flows_router)  # 服务编排（DAG）：多 Agent 并行/汇聚/判断
    from .observability_api import router as observability_router

    app.include_router(observability_router)  # Agent 观测：按 Agent 聚合执行/延迟/成本

    from eap.platform_gateway.runtime_config_api import router as runtime_router

    app.include_router(runtime_router)  # 运行时参数（并发/熔断/重试/降级）

    from eap.platform_gateway.users_api import router as users_router

    app.include_router(users_router)  # 新建用户 / 重置口令

    from eap.platform_gateway.alerts_api import router as alerts_router
    from eap.platform_gateway.evals_api import router as evals_router
    from eap.platform_gateway.metrics_api import router as metrics_router

    app.include_router(metrics_router)  # 监控指标聚合（应用×Agent×模型）
    app.include_router(alerts_router)  # 告警规则与事件（open/ack/closed）
    app.include_router(evals_router)  # 评测门禁：golden 用例 + 报告（M2）

    # 生产/打包后：同源托管前端（web/dist），开发期由 Vite dev server 代理 /api
    dist = Path(__file__).resolve().parents[3] / "web" / "dist"
    if dist.is_dir():
        app.mount("/", _CachedStatic(directory=str(dist), html=True), name="web")
        log.info("前端静态资源已挂载: %s", dist)
    return app


class _CachedStatic(StaticFiles):
    """静态资源缓存策略。

    为什么必须显式设置：
      默认响应没有任何 Cache-Control，浏览器按启发式规则自己猜 ——
      index.html 一旦被缓存，用户会一直加载**旧的 HTML**，
      而它引用的分块文件名在重新构建后已不存在（Vite 每次构建清空 dist），
      于是点任何菜单都是 404 → 表现为"很多功能不可用"。

    规则：
      /assets/*（文件名带内容哈希）→ 长缓存 immutable
      其余（尤其 index.html）→ 每次回源校验
    """

    async def get_response(self, path: str, scope):  # type: ignore[override]
        resp = await super().get_response(path, scope)
        # 用请求真实路径判断，而不是传入的 path —— 挂载在 "/" 时 path 形态不确定
        full = str(scope.get("path", ""))
        if "/assets/" in full or full.startswith("/assets"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        return resp


app = create_app()
