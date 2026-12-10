from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import Depends, Request

from eap.contracts import RunContext
from eap.errors import Unauthenticated
from eap.security.tokens import TokenVerifier
from eap.settings import Settings

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Identity:
    user_id: str
    roles: tuple[str, ...] = ()
    data_scope: str = ""
    user_type: str = ""
    token_version: int = 0
    dev_mode: bool = False


def _bearer(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return ""
    return auth[7:].strip()


async def get_identity(request: Request) -> Identity:
    """认证依赖。

    - disabled：仅非生产可用，身份由 x-eap-user-id 头提供（本地调试）
    - hs256 / jwks：必须携带 Bearer 令牌，验签通过后才返回身份

    注意：配置一律读 request.app.state.settings，绝不读全局 get_settings()。
    本仓多服务共存，全局默认值会覆盖掉当前服务的真实配置（曾导致 hs256 被当成 disabled）。
    """
    settings: Settings = request.app.state.settings
    cfg = settings.auth
    if cfg.mode == "disabled":
        if settings.is_prod:
            raise Unauthenticated("生产环境禁止 auth.mode=disabled")
        uid = request.headers.get("x-eap-user-id", "")
        if not uid:
            raise Unauthenticated("本地调试需提供 x-eap-user-id")
        log.warning("auth.mode=disabled：本地免鉴权（生产不可达）")
        return Identity(user_id=uid, data_scope=request.headers.get("x-eap-data-scope", ""), dev_mode=True)

    verifier: TokenVerifier = request.app.state.token_verifier
    token = _bearer(request)
    claims = verifier.verify(token)

    # 令牌只是"签发时的快照"：账号被停用、口令被重置后 token_version 会 +1，
    # 必须回库比对，否则"停用立即生效""改密踢下线"都只是纸面承诺。
    sm = getattr(request.app.state, "sessionmaker", None)
    if sm is not None:
        from sqlalchemy import select

        from eap.db.models import User

        async with sm() as sess:
            row = (await sess.execute(select(User.status, User.token_version).where(User.id == claims.user_id))).first()
        if row is None:
            raise Unauthenticated("账号不存在")
        status, token_version = row
        if status != "active":
            raise Unauthenticated("账号已停用")
        if int(token_version) != int(claims.token_version):
            raise Unauthenticated("登录状态已失效，请重新登录")

    return Identity(
        user_id=claims.user_id,
        roles=claims.roles,
        data_scope=claims.data_scope,
        user_type=claims.user_type,
        token_version=claims.token_version,
    )


async def require_run_context(
    request: Request,
    identity: Identity = Depends(get_identity),
) -> RunContext:
    """把已认证身份转成跨服务上下文。agent 由服务自己指定，不由调用方随意覆盖。"""
    from eap.observability import current_trace_id

    return RunContext(
        user_id=identity.user_id,
        session_id=request.headers.get("x-eap-session-id", "default"),
        run_id=request.headers.get("x-eap-run-id") or RunContext(user_id=identity.user_id).run_id,
        trace_id=current_trace_id(),
        data_scope=identity.data_scope,
        roles=identity.roles,
        agent=request.app.state.service_name if hasattr(request.app.state, "service_name") else "orchestrator",
    )
