"""IFS 业务系统客户端。

生产只允许 HttpIFSClient；FixtureIFSClient 在 staging/prod 构造即抛错，
从机制上保证"夹具数据不可能上线"。
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from eap.contracts import RunContext
from eap.errors import UpstreamError, UpstreamUnavailable
from eap.settings import Settings

log = logging.getLogger(__name__)


class IFSClient(Protocol):
    async def get_order_status(self, order_no: str, ctx: RunContext) -> dict[str, Any]: ...


class HttpIFSClient:
    """真实实现：走 IFS 的 HTTP 接口。超时 + 重试 + 错误码映射是硬要求。"""

    def __init__(self, base_url: str, token: str = "", timeout_s: float = 8.0, retries: int = 2) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout_s
        self._retries = retries

    def _headers(self, ctx: RunContext) -> dict[str, str]:
        h = {"x-eap-user-id": ctx.user_id, "x-eap-run-id": ctx.run_id}
        if self._token:
            h["authorization"] = f"Bearer {self._token}"
        return h

    async def get_order_status(self, order_no: str, ctx: RunContext) -> dict[str, Any]:
        @retry(
            stop=stop_after_attempt(self._retries + 1),
            wait=wait_exponential(multiplier=0.2, max=2),
            retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError)),
            reraise=True,
        )
        async def _call() -> dict[str, Any]:
            async with httpx.AsyncClient(timeout=self._timeout) as http:
                resp = await http.get(f"{self._base}/api/order/{order_no}", headers=self._headers(ctx))
            if resp.status_code == 404:
                return {"ok": False, "data": None, "error": f"IFS 中不存在单号 {order_no}"}
            if resp.status_code >= 500:
                raise UpstreamUnavailable(f"IFS 返回 {resp.status_code}")
            if resp.status_code >= 400:
                raise UpstreamError(f"IFS 返回 {resp.status_code}")
            return {"ok": True, "data": resp.json(), "error": ""}

        try:
            return await _call()
        except httpx.TimeoutException as exc:
            raise UpstreamUnavailable("IFS 超时") from exc
        except httpx.TransportError as exc:
            raise UpstreamUnavailable("IFS 不可达") from exc


class FixtureIFSClient:
    """仅 local/test。构造时显式校验环境，防止误用。"""

    _ROWS = {
        "PO202403210003": {
            "order_no": "PO202403210003",
            "type": "PO",
            "status": "已审批",
            "supplier": "SUP-042",
            "qty": 50,
            "warehouse": "NB",
        },
        "PR202403210001": {
            "order_no": "PR202403210001",
            "type": "PR",
            "status": "待审批",
            "supplier": None,
            "qty": 120,
            "warehouse": "SZ",
        },
    }

    def __init__(self, environment: str = "local") -> None:
        if environment in ("staging", "prod"):
            raise RuntimeError("FixtureIFSClient 禁止用于 staging/prod")
        log.warning("IFS 使用夹具客户端：仅限本地开发")

    async def get_order_status(self, order_no: str, ctx: RunContext) -> dict[str, Any]:
        row = self._ROWS.get(order_no)
        if row is None:
            return {"ok": False, "data": None, "error": f"IFS 中不存在单号 {order_no}"}
        return {"ok": True, "data": row, "error": ""}


class UnconfiguredIFSClient:
    """没配 IFS 地址时的替身。

    为什么不是"直接崩"：装平台的企业不一定马上接 IFS，
    服务起不来会让人以为整个平台坏了。这里和 Dify 适配器保持同一套语义：
      * 服务正常启动、健康检查通过
      * 工具清单为空（不暴露一个必然失败的工具，否则模型会反复试并编造理由）
      * 真被调到就返回明确的"未配置"，而不是抛栈
    """

    mode = "unconfigured"

    async def get_order_status(self, order_no: str, ctx: RunContext) -> dict[str, Any]:
        return {
            "ok": False,
            "data": None,
            "error": "IFS 未配置（请设置 EAP_SYSTEMS__IFS_BASE_URL 与 IFS_TOKEN）",
        }


def build_ifs_client(settings: Settings) -> IFSClient:
    if settings.systems.ifs_base_url:
        return HttpIFSClient(
            settings.systems.ifs_base_url,
            settings.systems.ifs_token.get_secret_value(),
            settings.systems.ifs_timeout_s,
            settings.upstream_retries,
        )
    if settings.is_prod:
        # 生产/预发没有真实地址：启动可以，但不提供工具（禁止夹具数据上线）
        log.warning("IFS 未配置：适配器以 unconfigured 模式运行，不暴露工具")
        return UnconfiguredIFSClient()  # type: ignore[return-value]
    return FixtureIFSClient(environment=settings.environment)
