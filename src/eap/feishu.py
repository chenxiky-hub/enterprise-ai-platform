"""飞书企业自建应用的网页登录与通讯录接入。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import ExternalIdentity, Role, User, UserRole
from eap.errors import Forbidden, InvalidRequest, NotFound, UpstreamUnavailable
from eap.settings import FeishuSettings

API = "https://open.feishu.cn/open-apis"
AUTHORIZE = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
LOGIN_COOKIE = "eap_fs_oauth"


def login_configured(cfg: FeishuSettings) -> bool:
    try:
        uri = urlsplit(cfg.redirect_uri)
        return bool(
            cfg.configured
            and uri.hostname
            and not (uri.username or uri.password or uri.query or uri.fragment)
            and (uri.scheme == "https" or (uri.scheme == "http" and uri.hostname in {"127.0.0.1", "localhost", "::1"}))
            and uri.path == "/v1/auth/feishu/callback"
        )
    except ValueError:
        return False


def authorize_url(cfg: FeishuSettings, state: str, verifier: str) -> str:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return (
        AUTHORIZE
        + "?"
        + urlencode(
            {
                "client_id": cfg.app_id,
                "redirect_uri": cfg.redirect_uri,
                "response_type": "code",
                "scope": "contact:user.base:readonly",
                "target_tenant": cfg.tenant_key,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    )


async def request_json(client: httpx.AsyncClient, method: str, path: str, **kwargs: Any) -> dict:
    try:
        response = await client.request(method, f"{API}/{path}", **kwargs)
    except httpx.RequestError as exc:
        raise UpstreamUnavailable("无法连接飞书，请检查平台服务器的网络") from exc
    try:
        body = response.json()
    except ValueError as exc:
        raise UpstreamUnavailable(f"飞书接口返回异常响应（HTTP {response.status_code}）") from exc
    code = body.get("code") if isinstance(body, dict) else None
    if code == 40004:
        raise UpstreamUnavailable("飞书应用无权读取该部门（40004），请检查应用数据权限中的通讯录范围")
    if code == 99991401:
        raise UpstreamUnavailable("飞书 IP 白名单拒绝了平台服务器的出口 IP（99991401）")
    if code == 99991672:
        raise UpstreamUnavailable("飞书应用缺少接口权限（99991672），请在权限管理中授权并发布应用")
    if not response.is_success or code != 0:
        raise UpstreamUnavailable("飞书拒绝请求，请检查应用权限或重新授权")
    return body


async def exchange_code(cfg: FeishuSettings, code: str, verifier: str) -> dict:
    async with httpx.AsyncClient(timeout=cfg.timeout_s) as client:
        token = await request_json(
            client,
            "POST",
            "authen/v2/oauth/token",
            json={
                "grant_type": "authorization_code",
                "client_id": cfg.app_id,
                "client_secret": cfg.app_secret.get_secret_value(),
                "code": code,
                "redirect_uri": cfg.redirect_uri,
                "code_verifier": verifier,
            },
        )
        access = token.get("access_token")
        if not isinstance(access, str) or not access:
            raise UpstreamUnavailable("飞书未返回用户访问令牌")
        result = await request_json(client, "GET", "authen/v1/user_info", headers={"Authorization": f"Bearer {access}"})
    info = result.get("data")
    if not isinstance(info, dict) or info.get("tenant_key") != cfg.tenant_key:
        raise Forbidden("该飞书账号不属于平台配置的企业")
    return info


def _subject(info: dict) -> str:
    subject = info.get("open_id")
    if not isinstance(subject, str) or not subject or len(subject) > 128:
        raise UpstreamUnavailable("飞书未返回有效的用户标识")
    return subject


def identity_filter(cfg: FeishuSettings) -> tuple:
    return (
        ExternalIdentity.provider == "feishu",
        ExternalIdentity.app_id == cfg.app_id,
        ExternalIdentity.tenant_key == cfg.tenant_key,
    )


async def resolve_user(
    session: AsyncSession, cfg: FeishuSettings, info: dict, *, allow_create: bool, role: Role | None = None
) -> tuple[User, bool]:
    subject = _subject(info)
    key = hashlib.sha256(json.dumps(["feishu", cfg.app_id, cfg.tenant_key, subject]).encode()).hexdigest()
    binding = await session.get(ExternalIdentity, key)
    if binding is not None:
        user = await session.get(User, binding.user_id)
        if user is not None:
            return user, False
        raise NotFound("飞书身份未关联可用的平台账号")
    if not allow_create:
        raise NotFound("飞书账号尚未导入，请联系管理员同步通讯录")
    if role is None and cfg.default_role:
        role = await default_role(session, cfg)
    user = User(
        id=f"u_fs_{key[:40]}",
        username=f"fs_{key[:40]}",
        user_type="local",
        display_name=str(info.get("name") or "飞书用户")[:64],
        status="active",
    )
    try:
        async with session.begin_nested():
            session.add(user)
            await session.flush()
            session.add(
                ExternalIdentity(
                    id=key,
                    provider="feishu",
                    app_id=cfg.app_id,
                    tenant_key=cfg.tenant_key,
                    subject=subject,
                    user_id=user.id,
                )
            )
            if role is not None:
                session.add(UserRole(user_id=user.id, role_id=role.id))
    except IntegrityError:
        binding = (
            await session.scalars(select(ExternalIdentity).where(ExternalIdentity.id == key).with_for_update())
        ).one_or_none()
        current = await session.get(User, binding.user_id, with_for_update=True) if binding else None
        if current is None:
            raise
        return current, False
    return user, True


async def default_role(session: AsyncSession, cfg: FeishuSettings) -> Role | None:
    if not cfg.default_role:
        return None
    role = (await session.scalars(select(Role).where(Role.code == cfg.default_role))).one_or_none()
    if role is None:
        raise InvalidRequest("飞书默认角色不存在")
    return role


@dataclass(slots=True)
class DirectoryMember:
    info: dict
    departments: set[str]


async def _pages(client: httpx.AsyncClient, path: str, params: dict) -> AsyncIterator[dict]:
    page_token = ""
    seen: set[str] = set()
    while True:
        query = {**params, "page_size": 50}
        if page_token:
            query["page_token"] = page_token
        result = await request_json(client, "GET", path, params=query)
        data = result.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("items", []), list):
            raise UpstreamUnavailable("飞书通讯录分页响应格式有误")
        for item in data.get("items", []):
            if not isinstance(item, dict):
                raise UpstreamUnavailable("飞书通讯录条目格式有误")
            yield item
        if not data.get("has_more"):
            return
        page_token = data.get("page_token")
        if not isinstance(page_token, str) or not page_token or page_token in seen:
            raise UpstreamUnavailable("飞书通讯录分页未返回有效游标")
        seen.add(page_token)


async def load_directory(cfg: FeishuSettings) -> tuple[dict[str, DirectoryMember], int]:
    members: dict[str, DirectoryMember] = {}
    try:
        async with asyncio.timeout(90), httpx.AsyncClient(timeout=cfg.timeout_s) as client:
            token = await request_json(
                client,
                "POST",
                "auth/v3/tenant_access_token/internal",
                json={"app_id": cfg.app_id, "app_secret": cfg.app_secret.get_secret_value()},
            )
            access = token.get("tenant_access_token")
            if not isinstance(access, str) or not access:
                raise UpstreamUnavailable("飞书未返回企业访问令牌")
            client.headers["Authorization"] = f"Bearer {access}"
            ids = {"department_id_type": "open_department_id", "user_id_type": "open_id"}
            queued = deque([(cfg.root_department_id, "")])
            seen: set[str] = set()
            while queued:
                dept_id, name = queued.popleft()
                if dept_id in seen:
                    continue
                seen.add(dept_id)
                async for info in _pages(
                    client, "contact/v3/users/find_by_department", {**ids, "department_id": dept_id}
                ):
                    status = info.get("status")
                    if isinstance(status, dict) and (status.get("is_resigned") or status.get("is_frozen")):
                        continue
                    member = members.setdefault(_subject(info), DirectoryMember(info, set()))
                    if name:
                        member.departments.add(name)
                async for child in _pages(
                    client, f"contact/v3/departments/{dept_id}/children", {**ids, "fetch_child": "false"}
                ):
                    child_id = child.get("open_department_id")
                    if (
                        not isinstance(child_id, str)
                        or not child_id
                        or not child_id.replace("_", "").replace("-", "").isalnum()
                    ):
                        raise UpstreamUnavailable("飞书未返回有效的部门标识")
                    child_name = str(child.get("name") or child_id)
                    queued.append((child_id, "/".join(part for part in (name, child_name) if part)))
    except TimeoutError as exc:
        raise UpstreamUnavailable("飞书通讯录同步超时，请缩小应用可见部门范围") from exc
    return members, len(seen)
