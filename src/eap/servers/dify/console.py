"""Dify Console API 客户端：只为拿 node_executions 和目录同步。

为什么不用 Service API：
  Service API（App Key）能跑工作流、能拿 run 汇总，但**没有节点级明细**。
  节点明细只在 Console API：`GET /console/api/apps/{app_id}/workflow-runs/{run_id}/node-executions`。

代价：需要管理员账号（邮箱+口令），且 token 会过期 → 这里做登录 + 过期重登。
凭据只从环境变量读，绝不落库、不写日志。

旧版登录使用原始口令和 JSON token。Cookie 模式使用 Base64 口令、
服务端签发的会话 Cookie 和 CSRF 请求头。
"""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Any

import httpx

from eap.errors import UpstreamError, UpstreamUnavailable
from eap.settings import DifySettings


class DifyConsoleClient:
    def __init__(self, settings: DifySettings) -> None:
        self._s = settings
        self._token = ""
        self._csrf = ""
        self._cookies = httpx.Cookies()
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        """目录需要登录凭据，节点明细还需要应用 ID。"""
        return bool(self._s.console_email and self._s.console_password.get_secret_value())

    @property
    def base(self) -> str:
        """api_base 形如 http://host:10000/v1 → 去掉 /v1 得到控制台根。"""
        return self._s.console_base.rstrip("/") or self._s.api_base.rstrip("/").removesuffix("/v1")

    async def _login(self) -> None:
        password = self._s.console_password.get_secret_value()
        if self._s.console_auth_mode == "cookie":
            password = base64.b64encode(password.encode()).decode()
        async with httpx.AsyncClient(timeout=30) as c:
            try:
                r = await c.post(
                    f"{self.base}/console/api/login",
                    json={"email": self._s.console_email, "password": password},
                )
            except httpx.HTTPError as exc:
                raise UpstreamUnavailable(f"Dify 控制台不可达: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise UpstreamError(f"Dify 控制台登录失败（HTTP {r.status_code}）", status=502)
        try:
            body = r.json()
        except ValueError as exc:
            raise UpstreamError("Dify 控制台登录返回了非 JSON 响应", status=502) from exc
        data = body.get("data") if isinstance(body, dict) else None
        token = (data.get("access_token") or "") if isinstance(data, dict) else ""
        cookies = httpx.Cookies()
        for cookie in r.cookies.jar:
            if cookie.name.removeprefix("__Host-") in {"access_token", "csrf_token"}:
                cookies.jar.set_cookie(cookie)
        cookie_values = {cookie.name: cookie.value for cookie in cookies.jar}
        csrf = cookie_values.get("__Host-csrf_token") or cookie_values.get("csrf_token") or ""
        token = cookie_values.get("__Host-access_token") or cookie_values.get("access_token") or token
        if not token:
            raise UpstreamError("Dify 控制台登录未返回 access_token", status=502)
        # 官方 token 有效期约 1 小时，这里保守按 40 分钟复用
        self._token = token
        self._csrf = csrf
        self._cookies = cookies
        self._expires_at = time.time() + 40 * 60

    async def _auth(self, rejected_token: str | None) -> tuple[str, str, httpx.Cookies]:
        async with self._lock:
            if not self._token or self._token == rejected_token or time.time() > self._expires_at:
                await self._login()
            return self._token, self._csrf, self._cookies

    async def _get(self, url: str) -> httpx.Response:
        rejected_token = None
        for attempt in range(2):
            token, csrf, cookies = await self._auth(rejected_token)
            headers = {"Authorization": f"Bearer {token}"}
            if csrf:
                headers["X-CSRF-Token"] = csrf
            async with httpx.AsyncClient(timeout=30, cookies=cookies) as c:
                try:
                    response = await c.get(url, headers=headers)
                except httpx.HTTPError as exc:
                    raise UpstreamUnavailable(f"Dify 控制台不可达: {type(exc).__name__}") from exc
            if response.status_code not in (401, 403) or attempt == 1:
                return response
            rejected_token = token
        raise AssertionError("Dify 控制台请求未返回")

    async def list_apps(self, page_size: int = 100) -> list[dict[str, Any]]:
        """列出工作区里的应用（用于目录同步）。"""
        if not self.configured:
            raise UpstreamError("Dify 控制台未配置（console_email / console_password）", status=502)
        url = f"{self.base}/console/api/apps?page=1&limit={page_size}"
        response = await self._get(url)
        if response.status_code != 200:
            raise UpstreamError(f"取应用列表失败（HTTP {response.status_code}）", status=502)
        return response.json().get("data") or []

    async def node_executions(self, run_id: str) -> list[dict[str, Any]]:
        """取一次工作流运行的节点明细（耗时 / token / 状态 / 前后置）。"""
        if not self.configured or not self._s.app_id:
            raise UpstreamError("Dify 控制台未配置（console_email / console_password / app_id）", status=502)

        url = f"{self.base}/console/api/apps/{self._s.app_id}/workflow-runs/{run_id}/node-executions"
        response = await self._get(url)
        if response.status_code == 404:
            return []
        if response.status_code != 200:
            raise UpstreamError(f"取节点明细失败（HTTP {response.status_code}）", status=502)
        return response.json().get("data") or []
