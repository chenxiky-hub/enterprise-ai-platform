"""钉钉扫码登录：授权码 → 钉钉身份 → 平台账号。

放在独立模块而不是某个服务里，因为路由挂在认证服务（/v1/auth/*），
而账号映射逻辑与通讯录同步共用同一套用户表。
"""

from __future__ import annotations

import logging
import secrets
import time
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import User
from eap.errors import InvalidRequest, NotFound, UpstreamError

log = logging.getLogger(__name__)

# state 防重放（进程内；多副本要换 Redis）
_STATES: dict[str, float] = {}
STATE_TTL_S = 300

# 一次性登录票据：回调用它换令牌，避免 token 出现在 URL/历史/Referer 里
_TICKETS: dict[str, tuple[str, float]] = {}
TICKET_TTL_S = 60


def new_login_ticket(user_id: str) -> str:
    now = time.time()
    for k, (_, exp) in list(_TICKETS.items()):
        if exp < now:
            _TICKETS.pop(k, None)
    ticket = secrets.token_urlsafe(24)
    _TICKETS[ticket] = (user_id, now + TICKET_TTL_S)
    return ticket


_CODE_TICKETS: dict[str, tuple[str, float]] = {}


def new_code_ticket(code: str) -> str:
    """把钉钉授权码先存起来，返回一个票据。

    为什么不在回调里直接换身份：
      换身份要访问钉钉（实测 320–370ms），这段时间浏览器是白等的。
      先 302 回前端、让它显示加载页，再在前端发起的请求里做这件事——
      总时长不变，但用户看到的是"正在验证授权"，而不是"页面没反应"。
    """
    now = time.time()
    for k, (_, exp) in list(_CODE_TICKETS.items()):
        if exp < now:
            _CODE_TICKETS.pop(k, None)
    ticket = secrets.token_urlsafe(24)
    _CODE_TICKETS[ticket] = (code, now + TICKET_TTL_S)
    return ticket


def consume_code_ticket(ticket: str) -> str:
    item = _CODE_TICKETS.pop(ticket, None)
    if item is None:
        return ""
    code, exp = item
    return code if exp > time.time() else ""


def consume_login_ticket(ticket: str) -> str:
    """票据只能用一次：取出即删。"""
    item = _TICKETS.pop(ticket, None)
    if item is None:
        return ""
    user_id, exp = item
    return user_id if exp > time.time() else ""


def build_authorize_url(*, app_key: str, redirect_uri: str) -> dict:
    state = secrets.token_urlsafe(16)
    now = time.time()
    for k, exp in list(_STATES.items()):
        if exp < now:
            _STATES.pop(k, None)
    _STATES[state] = now + STATE_TTL_S
    params = {
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "client_id": app_key,
        "scope": "openid",
        "state": state,
        "prompt": "consent",
    }
    return {"authorize_url": "https://login.dingtalk.com/oauth2/auth?" + urlencode(params), "state": state}


def consume_state(state: str) -> bool:
    """校验并消费 state；空 state 视为前端未启用校验（兼容掉）。"""
    if not state:
        return True
    exp = _STATES.pop(state, 0)
    return exp > time.time()


async def exchange_code(*, app_key: str, app_secret: str, code: str, timeout_s: float = 15.0) -> dict:
    """授权码换钉钉用户身份（unionId / nick / mobile）。"""
    async with httpx.AsyncClient(timeout=timeout_s) as c:
        r = await c.post(
            "https://api.dingtalk.com/v1.0/oauth2/userAccessToken",
            json={
                "clientId": app_key,
                "clientSecret": app_secret,
                "code": code,
                "grantType": "authorization_code",
            },
        )
    if r.status_code >= 400:
        raise UpstreamError(f"钉钉换取用户 token 失败：HTTP {r.status_code} {r.text[:150]}")
    access = r.json().get("accessToken")
    if not access:
        raise UpstreamError("钉钉未返回 accessToken")

    async with httpx.AsyncClient(timeout=timeout_s) as c:
        me = await c.get(
            "https://api.dingtalk.com/v1.0/contact/users/me",
            headers={"x-acs-dingtalk-access-token": access},
        )
    if me.status_code >= 400:
        raise UpstreamError(f"钉钉读取用户信息失败：HTTP {me.status_code}")
    return me.json()


async def map_to_local_user(
    session: AsyncSession,
    info: dict,
    *,
    auto_create: bool,
    display_name: str = "",
    mobile_fallback: str = "",
) -> User:
    """钉钉身份 → 本地账号。

    匹配顺序：dingtalk_user_id → 手机号 → （允许时）新建。
    先同步再登录是推荐路径；自动建号只是兜底，避免"能登录却查不到人"。
    """
    union_id = (info.get("unionId") or "").strip()
    mobile = (info.get("mobile") or mobile_fallback or "").strip()
    nick = (info.get("nick") or display_name or "").strip()

    row = None
    if union_id:
        row = (await session.execute(select(User).where(User.dingtalk_user_id == union_id))).scalar_one_or_none()
    if row is None and mobile:
        row = (await session.execute(select(User).where(User.mobile == mobile))).scalar_one_or_none()

    if row is None:
        if not auto_create:
            raise NotFound("该钉钉账号尚未同步到平台，请联系管理员先同步通讯录")
        row = User(
            id=f"u_{secrets.token_hex(6)}",
            user_type="dingtalk_employee",
            username=f"dt_{secrets.token_hex(5)}",
            display_name=nick or "钉钉用户",
            password_hash=f"!disabled-password!{secrets.token_hex(16)}",
            dingtalk_user_id=union_id or "",
            department="",
            contact_person=nick,
            mobile=mobile,
            email=(info.get("email") or ""),
            status="active",
        )
        session.add(row)
        await session.commit()
        log.info("钉钉首次登录，已自动建号 %s", row.id)

    if row.status != "active":
        raise InvalidRequest("账号已停用，请联系管理员")
    return row
