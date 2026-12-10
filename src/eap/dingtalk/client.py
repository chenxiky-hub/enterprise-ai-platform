"""钉钉通讯录客户端。

只做三件事：拿 token、读部门、读用户。**不写钉钉**（不建人、不改部门）——
平台是消费方，写操作交给 HR/钉钉自己，避免两边打架。

用 topapi（oapi.dingtalk.com）而不是新版 API：
  * 老接口一次就能把部门下的成员拉全，翻页更简单
  * 权限范围一致（都是"通讯录只读"）
  * base_url 可配置，本地能对着 mock 服务联调
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from eap.errors import InvalidRequest, UpstreamError

log = logging.getLogger(__name__)


@dataclass(slots=True)
class DingTalkUser:
    userid: str
    name: str = ""
    mobile: str = ""
    email: str = ""
    title: str = ""
    job_number: str = ""
    dept_ids: list[str] = field(default_factory=list)
    active: bool = True


@dataclass(slots=True)
class DingTalkDept:
    dept_id: str
    parent_id: str
    name: str
    order_no: int = 0


class DingTalkClient:
    """带 token 缓存的最小客户端（token 有效期 7200s，提前 5 分钟刷新）。"""

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        base_url: str = "https://oapi.dingtalk.com",
        timeout_s: float = 15.0,
        force_ipv4: bool = False,
    ) -> None:
        if not app_key or not app_secret:
            raise InvalidRequest(
                "钉钉未配置：需要 EAP_DINGTALK__APP_KEY / APP_SECRET",
                details={"hint": "secret 只放环境变量，不要提交到 git"},
            )
        self._app_key = app_key
        self._app_secret = app_secret
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s
        # 出口白名单按 IPv4 配置时，使用 IPv4 源地址直连。
        self._force_ipv4 = force_ipv4
        self._token: str = ""
        self._token_exp: float = 0.0

    async def _http(self) -> httpx.AsyncClient:
        if not self._force_ipv4:
            return httpx.AsyncClient(base_url=self._base, timeout=self._timeout)
        return httpx.AsyncClient(
            base_url=self._base,
            timeout=self._timeout,
            # 这里是「本地源地址」，不是监听端口：绑定 0.0.0.0 只为了让出口走 IPv4
            transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"),  # noqa: S104
        )

    async def token(self) -> str:
        if self._token and time.time() < self._token_exp:
            return self._token
        async with await self._http() as c:
            r = await c.get("/gettoken", params={"appkey": self._app_key, "appsecret": self._app_secret})
        data = _unwrap(r, "获取 access_token")
        self._token = data["access_token"]
        # 提前 300 秒过期，避免临界点 401
        self._token_exp = time.time() + max(60, int(data.get("expires_in", 7200)) - 300)
        log.info("钉钉 access_token 已刷新，有效期 %ss", data.get("expires_in"))
        return self._token

    async def _post(self, path: str, payload: dict[str, Any], what: str) -> dict[str, Any]:
        token = await self.token()
        async with await self._http() as c:
            r = await c.post(path, params={"access_token": token}, json=payload)
        return _unwrap(r, what)

    async def sub_departments(self, dept_id: str) -> list[DingTalkDept]:
        """直属子部门（不递归）。"""
        data = await self._post("/topapi/v2/department/listsub", {"dept_id": int(dept_id)}, "读取子部门")
        out: list[DingTalkDept] = []
        for item in data.get("result") or []:
            out.append(
                DingTalkDept(
                    dept_id=str(item.get("dept_id")),
                    parent_id=str(item.get("parent_id", dept_id)),
                    name=item.get("name", "") or "",
                    order_no=int(item.get("order", 0) or 0),
                )
            )
        return out

    async def dept_detail(self, dept_id: str) -> DingTalkDept | None:
        """单个部门详情（主要用来取根部门的真实名称，通常是公司名）。"""
        try:
            data = await self._post("/topapi/v2/department/get", {"dept_id": int(dept_id)}, "读取部门详情")
        except UpstreamError as exc:
            log.warning("读取部门 %s 详情失败：%s", dept_id, exc)
            return None
        r = data.get("result") or {}
        if not r:
            return None
        return DingTalkDept(
            dept_id=str(r.get("dept_id", dept_id)),
            parent_id=str(r.get("parent_id", "") or ""),
            name=r.get("name", "") or "",
            order_no=int(r.get("order", 0) or 0),
        )

    async def users_in_dept(self, dept_id: str) -> list[DingTalkUser]:
        """部门下全部成员（自动翻页）。"""
        users: list[DingTalkUser] = []
        cursor = 0
        while True:
            data = await self._post(
                "/topapi/v2/user/list",
                {"dept_id": int(dept_id), "cursor": cursor, "size": 100},
                "读取部门成员",
            )
            result = data.get("result") or {}
            for item in result.get("list") or []:
                users.append(
                    DingTalkUser(
                        userid=str(item.get("userid")),
                        name=item.get("name", "") or "",
                        mobile=item.get("mobile", "") or "",
                        email=item.get("email", "") or "",
                        title=item.get("title", "") or "",
                        job_number=item.get("job_number", "") or "",
                        dept_ids=[str(d) for d in item.get("dept_id_list") or []],
                        active=True,
                    )
                )
            if not result.get("has_more"):
                break
            cursor = int(result.get("next_cursor", 0) or 0)
        return users

    async def user_detail(self, userid: str) -> DingTalkUser | None:
        try:
            data = await self._post("/topapi/v2/user/get", {"userid": userid}, "读取用户详情")
        except UpstreamError as exc:
            log.warning("读取用户 %s 失败：%s", userid, exc)
            return None
        r = data.get("result") or {}
        return DingTalkUser(
            userid=str(r.get("userid", userid)),
            name=r.get("name", "") or "",
            mobile=r.get("mobile", "") or "",
            email=r.get("email", "") or "",
            title=r.get("title", "") or "",
            job_number=r.get("job_number", "") or "",
            dept_ids=[str(d) for d in r.get("dept_id_list") or []],
            active=True,
        )

    async def user_by_mobile(self, mobile: str) -> DingTalkUser | None:
        """扫码登录兜底：拿到手机号时反查钉钉 userid。"""
        try:
            data = await self._post("/topapi/v2/user/getbymobile", {"mobile": mobile}, "按手机号查用户")
        except UpstreamError:
            return None
        r = data.get("result") or {}
        if not r.get("userid"):
            return None
        return DingTalkUser(userid=str(r["userid"]), name=r.get("name", "") or "", mobile=mobile)


def _unwrap(resp: httpx.Response, what: str) -> dict[str, Any]:
    """钉钉统一是 HTTP 200 + errcode，必须看 errcode 而不是状态码。"""
    if resp.status_code >= 400:
        raise UpstreamError(f"钉钉{what}失败：HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise UpstreamError(f"钉钉{what}失败：返回非 JSON") from exc
    code = data.get("errcode", 0)
    if code not in (0, None):
        raise UpstreamError(f"钉钉{what}失败：errcode={code} {data.get('errmsg', '')}")
    return data
