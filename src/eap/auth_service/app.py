"""自建鉴权服务。

本期范围（跑通流程）：
  POST /v1/auth/login    账号口令换取 access + refresh
  POST /v1/auth/refresh  刷新令牌（轮换：旧的立即作废）
  GET  /v1/auth/me       当前身份 + 角色 + 生效权限
  POST /v1/auth/logout   撤销该用户全部 refresh token
  POST /v1/admin/users   创建用户（需 admin:user:write）

设计说明：
- 权限不进 JWT，每次按 user_id 从库读，保证撤销即时生效
- refresh token 只存 sha256，明文仅返回一次
- 支持账号口令，以及独立配置的钉钉和飞书授权登录
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from eap import feishu
from eap.app_factory import create_service_app
from eap.contracts import AuditEvent
from eap.db import get_session
from eap.db.models import ExternalLoginChallenge, RefreshToken, Role, User, UserRole
from eap.dingtalk.login import (
    build_authorize_url,
    consume_code_ticket,
    consume_login_ticket,
    consume_state,
    exchange_code,
    map_to_local_user,
    new_code_ticket,
)
from eap.errors import Conflict, Forbidden, InvalidRequest, NotFound, Unauthenticated
from eap.observability import emit_audit
from eap.security import Identity, get_identity
from eap.security.passwords import hash_password, verify_password
from eap.security.rbac import load_grants, load_role_codes, require_permission
from eap.security.tokens import hash_refresh_token, issue_access_token, new_refresh_token
from eap.settings import Settings, get_settings

SERVICE = "auth-service"
log = logging.getLogger(__name__)

ACCESS_TTL_S = 3600
REFRESH_TTL_D = 14

router = APIRouter()


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class RefreshIn(BaseModel):
    refresh_token: str = Field(min_length=10)


class UserCreateIn(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)
    user_type: str = Field(default="dingtalk_employee", pattern="^(dingtalk_employee|external)$")
    display_name: str = Field(default="", max_length=64)
    data_scope: str = Field(default="", max_length=256)
    roles: list[str] = Field(default_factory=list)
    dingtalk_user_id: str | None = None
    company_name: str = ""
    contact_person: str = ""
    mobile: str = ""
    email: str = ""


async def _perms(session: AsyncSession, user: User) -> set[str]:
    """登录响应里带的权限集合。与 /v1/auth/me 同一个来源（load_grants），不另起口径。"""
    perms, _is_super = await load_grants(session, user.id)
    return perms


async def _tokens_for_user(
    session: AsyncSession, request: Request, user: User, *, audit_kind: str = "auth.dingtalk_login"
) -> dict:
    """签发令牌（登录/换票共用一份逻辑，避免两条路径口径不一致）。"""
    roles = await load_role_codes(session, user.id)
    token, expires_in = issue_access_token(
        request.app.state.settings.auth,
        subject=user.id,
        user_type=user.user_type,
        roles=roles,
        data_scope=user.data_scope,
        token_version=user.token_version,
        ttl_s=ACCESS_TTL_S,
    )
    refresh_plain, refresh_hash = new_refresh_token()
    session.add(
        RefreshToken(
            id=f"rt_{refresh_hash[:24]}",
            user_id=user.id,
            token_hash=refresh_hash,
            expires_at=datetime.now(UTC) + timedelta(days=REFRESH_TTL_D),
        )
    )
    user.last_login_at = datetime.now(UTC)
    await session.commit()
    emit_audit(AuditEvent(kind=audit_kind, actor=user.id, subject="login", outcome="ok", agent=SERVICE, detail={}))
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "refresh_token": refresh_plain,
        "user": _user_public(user),
        "permissions": sorted(await _perms(session, user)),
    }


def _user_public(u: User) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "user_type": u.user_type,
        "display_name": u.display_name,
        "department": u.department,
        "company_name": u.company_name,
        "mobile": u.mobile,
        "email": u.email,
        "data_scope": u.data_scope,
        "status": u.status,
        "is_superuser": u.is_superuser,
        "must_change_password": u.must_change_password,
    }


@router.post("/v1/auth/login")
async def login(body: LoginIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    settings: Settings = request.app.state.settings

    # 撞库防护：按 username 计数，不按 IP（内网 NAT 场景 IP 无意义）
    decision = await request.app.state.rate_limiter.acquire(f"login:{body.username}", limit=10, window_s=60)
    decision.raise_if_denied("login")

    user = (await session.execute(select(User).where(User.username == body.username))).scalar_one_or_none()
    if user is None or not user.password_hash or not verify_password(body.password, user.password_hash):
        emit_audit(
            AuditEvent(
                kind="auth.fail",
                actor=body.username,
                subject="login",
                outcome="denied",
                agent=SERVICE,
                detail={"reason": "bad_credentials"},
            )
        )
        raise Unauthenticated("账号或口令错误")

    if user.status != "active":
        raise Forbidden("账号已禁用")

    roles = await load_role_codes(session, user.id)
    token, expires_in = issue_access_token(
        settings.auth,
        subject=user.id,
        user_type=user.user_type,
        roles=roles,
        data_scope=user.data_scope,
        token_version=user.token_version,
        ttl_s=ACCESS_TTL_S,
    )
    refresh_plain, refresh_hash = new_refresh_token()
    session.add(
        RefreshToken(
            id=f"rt_{refresh_hash[:24]}",
            user_id=user.id,
            token_hash=refresh_hash,
            expires_at=datetime.now(UTC) + timedelta(days=REFRESH_TTL_D),
        )
    )
    user.last_login_at = datetime.now(UTC)

    emit_audit(
        AuditEvent(
            kind="auth.login",
            actor=user.id,
            subject="login",
            outcome="ok",
            agent=SERVICE,
            detail={"user_type": user.user_type, "roles": roles},
        )
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "refresh_token": refresh_plain,
        "user": _user_public(user),
        # 顺手把权限带上：前端就不必再发一次 /v1/auth/me
        # （登录到可用之间的每个往返都在拖慢"进站"体验）
        "permissions": sorted(await _perms(session, user)),
    }


@router.post("/v1/auth/refresh")
async def refresh(body: RefreshIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    settings: Settings = request.app.state.settings
    token_hash = hash_refresh_token(body.refresh_token)
    row = (
        await session.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    ).scalar_one_or_none()

    now = datetime.now(UTC)
    if row is None or row.revoked_at is not None:
        raise Unauthenticated("刷新令牌无效或已过期")
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
    if expires <= now:
        raise Unauthenticated("刷新令牌无效或已过期")

    user = await session.get(User, row.user_id)
    if user is None or user.status != "active":
        raise Unauthenticated("账号不可用")

    # 轮换：旧的立即作废
    row.revoked_at = now
    roles = await load_role_codes(session, user.id)
    token, expires_in = issue_access_token(
        settings.auth,
        subject=user.id,
        user_type=user.user_type,
        roles=roles,
        data_scope=user.data_scope,
        token_version=user.token_version,
        ttl_s=ACCESS_TTL_S,
    )
    new_plain, new_hash = new_refresh_token()
    session.add(
        RefreshToken(
            id=f"rt_{new_hash[:24]}",
            user_id=user.id,
            token_hash=new_hash,
            expires_at=now + timedelta(days=REFRESH_TTL_D),
        )
    )
    return {"access_token": token, "token_type": "bearer", "expires_in": expires_in, "refresh_token": new_plain}


@router.get("/v1/auth/me")
async def me(identity: Identity = Depends(get_identity), session: AsyncSession = Depends(get_session)) -> dict:
    user = await session.get(User, identity.user_id)
    if user is None:
        raise NotFound("用户不存在")
    grants, is_super = await load_grants(session, user.id)
    return {
        "user": _user_public(user),
        "roles": await load_role_codes(session, user.id),
        "permissions": ["*"] if is_super else sorted(grants),
    }


@router.post("/v1/auth/logout")
async def logout(identity: Identity = Depends(get_identity), session: AsyncSession = Depends(get_session)) -> dict:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == identity.user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    emit_audit(AuditEvent(kind="auth.logout", actor=identity.user_id, subject="logout", outcome="ok", agent=SERVICE))
    return {"ok": True}


@router.post("/v1/admin/users")
async def create_user(
    body: UserCreateIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Identity = Depends(require_permission("admin:user:write")),
) -> dict:
    exists = (await session.execute(select(User).where(User.username == body.username))).scalar_one_or_none()
    if exists:
        raise Conflict(f"用户名已存在: {body.username}")

    user = User(
        id=f"u_{body.username}",
        username=body.username,
        user_type=body.user_type,
        display_name=body.display_name or body.username,
        password_hash=hash_password(body.password),
        dingtalk_user_id=body.dingtalk_user_id,
        company_name=body.company_name,
        contact_person=body.contact_person,
        mobile=body.mobile,
        email=body.email,
        data_scope=body.data_scope,
    )
    session.add(user)
    await session.flush()
    for code in body.roles:
        role = (await session.execute(select(Role).where(Role.code == code))).scalar_one_or_none()
        if role is None:
            raise NotFound(f"角色不存在: {code}")
        session.add(UserRole(user_id=user.id, role_id=role.id))
    emit_audit(
        AuditEvent(
            kind="admin.user_create",
            actor=actor.user_id,
            subject=user.id,
            outcome="ok",
            agent=SERVICE,
            detail={"user_type": body.user_type},
        )
    )
    return {"user": _user_public(user)}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = create_service_app(service_name=SERVICE, title="Auth Service", settings=settings)
    app.include_router(router)
    # 演示台仅非生产挂载：生产环境这段代码根本不会执行，路由不存在
    if settings.environment in ("local", "dev", "test"):
        from eap.devtools.demo import router as demo_router

        app.include_router(demo_router)
    return app


# ---------------------------------------------------------------- 钉钉扫码登录
def _public_base(request: Request) -> str:
    """浏览器实际访问的根地址。

    /v1/auth/* 会被平台网关反代到本服务（Host 已透传），
    所以不能直接用 request.base_url（那是 127.0.0.1:9001）。
    """
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}".rstrip("/")


@router.get("/v1/auth/dingtalk/config")
async def dingtalk_config(request: Request) -> dict:
    """登录页用：只回答"能不能扫码"，不泄露任何密钥。"""
    dt = request.app.state.settings.dingtalk
    return {"enabled": dt.configured, "corp_id": dt.corp_id}


@router.post("/v1/auth/dingtalk/qrcode")
async def dingtalk_qrcode(request: Request) -> dict:
    dt = request.app.state.settings.dingtalk
    if not dt.configured:
        raise InvalidRequest(
            "钉钉未启用",
            details={"hint": "设置 EAP_DINGTALK__ENABLED=true 与 APP_KEY/APP_SECRET（secret 走环境变量）"},
        )
    # 回调地址：**谁进来回谁**。
    # 写死一个地址会出这种事：从隧道域名进、扫码后被送回内网 IP，
    # 外网用户的浏览器打不开 → 空白页；就算打开了，token 也落在另一个 origin。
    # 只有钉钉后台仅登记了单一域名、必须固定时，才用 force_redirect_uri 覆盖。
    redirect = (
        dt.redirect_uri
        if (dt.force_redirect_uri and dt.redirect_uri)
        else f"{_public_base(request)}/v1/auth/dingtalk/callback"
    )
    log.info("钉钉扫码回调地址：%s（force=%s）", redirect, dt.force_redirect_uri)
    return build_authorize_url(app_key=dt.app_key, redirect_uri=redirect)


class DingTalkCallbackIn(BaseModel):
    code: str = Field(min_length=1)
    state: str = ""


@router.post("/v1/auth/dingtalk/callback")
async def dingtalk_callback(
    body: DingTalkCallbackIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """授权码 → 钉钉身份 → 本地账号 → 平台 JWT（权限仍不进 JWT）。"""
    dt = request.app.state.settings.dingtalk
    if not dt.configured:
        raise InvalidRequest("钉钉未启用")
    if not consume_state(body.state):
        raise InvalidRequest("登录状态已过期，请重新扫码")

    info = await exchange_code(
        app_key=dt.app_key, app_secret=dt.app_secret.get_secret_value(), code=body.code, timeout_s=dt.timeout_s
    )
    user = await map_to_local_user(session, info, auto_create=dt.auto_create_users)

    roles = await load_role_codes(session, user.id)
    token, expires_in = issue_access_token(
        request.app.state.settings.auth,
        subject=user.id,
        user_type=user.user_type,
        roles=roles,
        data_scope=user.data_scope,
        token_version=user.token_version,
        ttl_s=ACCESS_TTL_S,
    )
    refresh_plain, refresh_hash = new_refresh_token()
    session.add(
        RefreshToken(
            id=f"rt_{refresh_hash[:24]}",
            user_id=user.id,
            token_hash=refresh_hash,
            expires_at=datetime.now(UTC) + timedelta(days=REFRESH_TTL_D),
        )
    )
    user.last_login_at = datetime.now(UTC)
    await session.commit()
    emit_audit(
        AuditEvent(
            kind="auth.dingtalk_login",
            actor=user.id,
            subject="login",
            outcome="ok",
            agent=SERVICE,
            detail={"union_id_tail": (info.get("unionId") or "")[-6:]},
        )
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "refresh_token": refresh_plain,
        "user": _user_public(user),
        "permissions": sorted(await _perms(session, user)),
    }


@router.get("/v1/auth/dingtalk/callback")
async def dingtalk_callback_get(
    request: Request,
    code: str = "",
    state: str = "",
) -> RedirectResponse:
    """钉钉把浏览器重定向到这里（GET）。

    这里**只做三件秒级的事**：校验 state、把授权码换成票据、302 回前端。
    换钉钉身份（要访问钉钉，实测 320–370ms）挪到 /exchange 里做——
    总耗时不变，但用户看到的是我们自己的加载页，而不是一个"没反应的页面"。
    """
    dt = request.app.state.settings.dingtalk
    base = _public_base(request)

    if not dt.configured:
        return RedirectResponse(f"{base}/?dt_error=" + quote("钉钉未启用"), status_code=302)
    if not code:
        return RedirectResponse(f"{base}/?dt_error=" + quote("缺少授权码"), status_code=302)
    if not consume_state(state):
        return RedirectResponse(f"{base}/?dt_error=" + quote("登录已过期，请重新扫码"), status_code=302)

    ticket = new_code_ticket(code)
    return RedirectResponse(f"{base}/?dt_ticket={ticket}", status_code=302)


class TicketIn(BaseModel):
    ticket: str = Field(min_length=8)


@router.post("/v1/auth/dingtalk/exchange")
async def dingtalk_exchange(body: TicketIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """一次性票据换令牌（票据 60 秒失效，且只能用一次）。

    两种票据：
      * 授权码票据（新路径）：在这里完成"码换身份"，前端全程有加载页
      * 用户票据（兼容旧路径）：直接按 user_id 发令牌
    """
    dt = request.app.state.settings.dingtalk
    code = consume_code_ticket(body.ticket)
    if code:
        if not dt.configured:
            raise InvalidRequest("钉钉未启用")
        try:
            info = await exchange_code(
                app_key=dt.app_key, app_secret=dt.app_secret.get_secret_value(), code=code, timeout_s=dt.timeout_s
            )
            user = await map_to_local_user(session, info, auto_create=dt.auto_create_users)
        except Exception as exc:
            log.warning("钉钉换票失败：%s", exc)
            raise Unauthenticated(f"钉钉授权失败：{str(exc)[:80] or '请重新扫码'}") from exc
        if user is None or user.status != "active":
            raise Forbidden("账号不可用")
        return await _tokens_for_user(session, request, user)

    user_id = consume_login_ticket(body.ticket)
    if not user_id:
        raise Unauthenticated("登录票据无效或已过期，请重新扫码")
    user = await session.get(User, user_id)
    if user is None or user.status != "active":
        raise Forbidden("账号不可用")
    return await _tokens_for_user(session, request, user)


_FEISHU_COOKIE_PATH = "/v1/auth/feishu"


def _feishu_challenge_key(request: Request, browser_key: str) -> str:
    cfg = request.app.state.settings.feishu
    return sha256(f"feishu:{cfg.app_id}:{cfg.tenant_key}:{browser_key}".encode()).hexdigest()


@router.get("/v1/auth/providers")
async def login_providers(request: Request) -> dict:
    settings: Settings = request.app.state.settings
    return {"dingtalk": settings.dingtalk.configured, "feishu": feishu.login_configured(settings.feishu)}


@router.post("/v1/auth/feishu/authorize")
async def feishu_authorize(request: Request, response: Response, session: AsyncSession = Depends(get_session)) -> dict:
    cfg = request.app.state.settings.feishu
    if not feishu.login_configured(cfg):
        raise InvalidRequest("飞书网页登录未启用")
    decision = await request.app.state.rate_limiter.acquire("auth:feishu:authorize", limit=240, window_s=60)
    decision.raise_if_denied("飞书网页登录")
    state = secrets.token_urlsafe(32)
    browser_key = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    now = datetime.now(UTC)
    await session.execute(delete(ExternalLoginChallenge).where(ExternalLoginChallenge.expires_at <= now))
    session.add(
        ExternalLoginChallenge(
            id=_feishu_challenge_key(request, browser_key),
            state_hash=sha256(state.encode()).hexdigest(),
            verifier=verifier,
            expires_at=now + timedelta(minutes=5),
        )
    )
    await session.commit()
    response.set_cookie(
        feishu.LOGIN_COOKIE,
        browser_key,
        max_age=300,
        httponly=True,
        secure=cfg.redirect_uri.lower().startswith("https://"),
        samesite="lax",
        path=_FEISHU_COOKIE_PATH,
    )
    response.headers["Cache-Control"] = "no-store"
    return {"authorize_url": feishu.authorize_url(cfg, state, verifier)}


class FeishuCallbackIn(BaseModel):
    code: str = Field(default="", max_length=512)
    state: str = Field(default="", max_length=128)


@router.post("/v1/auth/feishu/callback")
async def feishu_callback(
    body: FeishuCallbackIn, request: Request, session: AsyncSession = Depends(get_session)
) -> RedirectResponse:
    cfg = request.app.state.settings.feishu
    browser_key = request.cookies.get(feishu.LOGIN_COOKIE, "")
    if not (feishu.login_configured(cfg) and body.code and body.state and 0 < len(browser_key) <= 128):
        return RedirectResponse("/?fs_error=1", status_code=302, headers={"Cache-Control": "no-store"})
    now = datetime.now(UTC)
    result = await session.execute(
        update(ExternalLoginChallenge)
        .where(
            ExternalLoginChallenge.id == _feishu_challenge_key(request, browser_key),
            ExternalLoginChallenge.state_hash == sha256(body.state.encode()).hexdigest(),
            ExternalLoginChallenge.expires_at > now,
            ExternalLoginChallenge.code == "",
        )
        .values(code=body.code, expires_at=now + timedelta(seconds=60))
    )
    await session.commit()
    return RedirectResponse(
        "/?fs_login=1" if result.rowcount == 1 else "/?fs_error=1",
        status_code=302,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.post("/v1/auth/feishu/exchange")
async def feishu_exchange(request: Request, response: Response, session: AsyncSession = Depends(get_session)) -> dict:
    cfg = request.app.state.settings.feishu
    browser_key = request.cookies.get(feishu.LOGIN_COOKIE, "")
    if not feishu.login_configured(cfg) or not 0 < len(browser_key) <= 128:
        raise Unauthenticated("飞书登录状态无效，请重新登录")
    now = datetime.now(UTC)
    valid = (
        ExternalLoginChallenge.id == _feishu_challenge_key(request, browser_key),
        ExternalLoginChallenge.expires_at > now,
        ExternalLoginChallenge.code != "",
    )
    pending = (
        await session.execute(select(ExternalLoginChallenge.code, ExternalLoginChallenge.verifier).where(*valid))
    ).one_or_none()
    if pending is None:
        raise Unauthenticated("飞书登录状态无效，请重新登录")
    consumed = await session.execute(delete(ExternalLoginChallenge).where(*valid))
    if consumed.rowcount != 1:
        raise Unauthenticated("飞书登录状态无效，请重新登录")
    await session.commit()
    info = await feishu.exchange_code(cfg, pending.code, pending.verifier)
    user, _ = await feishu.resolve_user(session, cfg, info, allow_create=cfg.auto_create_users)
    if user.status != "active":
        raise Forbidden("账号不可用，请联系管理员")
    response.delete_cookie(feishu.LOGIN_COOKIE, path=_FEISHU_COOKIE_PATH)
    response.headers["Cache-Control"] = "no-store"
    return await _tokens_for_user(session, request, user, audit_kind="auth.feishu_login")


class ChangePasswordIn(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


@router.post("/v1/auth/change-password")
async def change_password(
    body: ChangePasswordIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    """当前用户改密（首次登录强制改密也走这里）。

    改完 token_version+1：所有旧 token 立刻失效，必须重新登录。
    """
    from eap.security.passwords import hash_password, verify_password

    user = await session.get(User, identity.user_id)
    if user is None:
        raise NotFound("用户不存在")
    if not verify_password(body.old_password, user.password_hash):
        raise InvalidRequest("原口令不正确")
    if body.old_password == body.new_password:
        raise InvalidRequest("新口令不能与原口令相同")

    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    user.token_version += 1
    await session.commit()
    emit_audit(
        AuditEvent(
            kind="auth.change_password",
            actor=user.id,
            subject="password",
            outcome="ok",
            agent=SERVICE,
            detail={},
        )
    )
    return {"ok": True, "relogin_required": True}


@router.get("/v1/auth/profile")
async def my_profile(
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    user = await session.get(User, identity.user_id)
    if user is None:
        raise NotFound("用户不存在")
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "user_type": user.user_type,
        "department": user.department,
        "must_change_password": user.must_change_password,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


app = create_app()
