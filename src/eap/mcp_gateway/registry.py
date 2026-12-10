"""上游 MCP 服务发现与调用。

上游从哪来（优先级）：
  1. 数据库 ``mcp_servers``（管理端在界面上"发布"的服务，含地址与凭据）
  2. ``EAP_MCP__UPSTREAMS`` 配置（兼容老部署 / 本地开发）

鉴权注入规则（关键）：
  * ``passthrough``：透传调用方令牌 —— 用于我们自己的适配器（它要按用户做工具级鉴权）
  * ``bearer`` / ``header``：使用**该服务自己的凭据**，覆盖 Authorization
    —— 用于 IFS 这类"自己有 appKey"的第三方 MCP 服务
  * ``none``：不带头
  无论哪种，都会附加 ``X-EAP-User-Id`` / ``X-EAP-Data-Scope``，
  下游想按用户区分时可以直接用（不必依赖我们的令牌格式）。

凭据安全：密文只在内存里解密后用于出站请求，不写日志、不进异常、不进 trace。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass

import httpx
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import McpServer, McpSystem
from eap.mcp_gateway.rest import RestToolConfig, probe_rest, rest_target_allowed
from eap.settings import Settings

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RemoteTool:
    name: str
    description: str
    input_schema: dict
    risk: str  # read | write（未知一律按 write，fail-closed）
    upstream: str

    def to_public(self) -> dict:
        """对外（/v1/tools 与模型工具箱）暴露的字段。

        ``input_schema`` 必须下发：模型要靠它生成参数，缺了就只能瞎猜。
        """
        return {
            "name": self.name,
            "description": self.description,
            "risk": self.risk,
            "upstream": self.upstream,
            "input_schema": self.input_schema,
        }


@dataclass(frozen=True, slots=True)
class UpstreamConfig:
    name: str
    base_url: str
    auth_type: str = "passthrough"  # passthrough | bearer | header | none
    header_name: str = "Authorization"
    secret: str = ""  # 已解密的明文，仅在内存中使用
    timeout_s: float = 15.0
    published_tools: tuple[str, ...] | None = None
    endpoint_url: str | None = None
    rest_tool: RestToolConfig | None = None

    @property
    def endpoint(self) -> str:
        return self.endpoint_url or f"{self.base_url}/mcp"

    def configured_tool(self) -> RemoteTool:
        config = self.rest_tool
        assert config is not None
        return RemoteTool(config.name, config.description, config.input_schema(), "read", self.name)


async def load_upstreams(session: AsyncSession, settings: Settings) -> list[UpstreamConfig]:
    """数据库优先，配置兜底；两者按名字合并（DB 覆盖同名配置）。"""
    out: dict[str, UpstreamConfig] = {}

    from eap.security.secrets import SecretBox

    # 取**全部**行：若只取"启用行"，数据库里停用过的服务会被配置兜底重新注入，
    # 表现就是"点了停用，广场里还在"。
    rows = (await session.execute(select(McpServer))).scalars().all()
    disabled_systems = set((await session.scalars(select(McpSystem.name).where(McpSystem.enabled.is_(False)))).all())
    for r in rows:
        if not r.enabled or r.system_name in disabled_systems or not (r.base_url or r.endpoint_url):
            continue  # 停用、或只有展示信息（地址由配置提供）
        rest_tool = None
        if r.transport == "rest":
            if not r.endpoint_url or not rest_target_allowed(r.endpoint_url, settings.mcp.rest_allowed_origins):
                continue
            try:
                rest_tool = RestToolConfig.model_validate(r.rest_tool)
            except ValidationError:
                log.error("HTTP API 工具配置无效 server=%s", r.name)
                continue
        secret = ""
        if r.auth_secret_ct:
            try:
                box = SecretBox(settings.security.secret_key.get_secret_value())
                secret = box.decrypt(r.auth_secret_ct)
            except Exception:
                # 主密钥换了就解不开：跳过该服务而不是带着空凭据去调用
                log.error("MCP 服务凭据解密失败（跳过该服务）server=%s", r.name)
                continue
        out[r.name] = UpstreamConfig(
            name=r.name,
            base_url=r.base_url.rstrip("/"),
            auth_type=r.auth_type or "passthrough",
            header_name=r.auth_header_name or "Authorization",
            secret=secret,
            timeout_s=settings.mcp.timeout_s,
            published_tools=None if r.published_tools is None else tuple(r.published_tools),
            endpoint_url=r.endpoint_url,
            rest_tool=rest_tool,
        )

    by_name = {r.name: r for r in rows}
    for name, base in (settings.mcp.upstreams or {}).items():
        row = by_name.get(name)
        if row is not None and (
            not row.enabled
            or row.system_name in disabled_systems
            or row.base_url
            or row.endpoint_url
            or row.transport == "rest"
        ):
            continue  # 数据库里停用了 → 配置不得把它重新激活
        if name in out:
            continue  # 数据库已提供地址，以数据库为准
        out[name] = UpstreamConfig(
            name=name,
            base_url=base.rstrip("/"),
            auth_type="passthrough",
            timeout_s=settings.mcp.timeout_s,
            published_tools=None if row is None or row.published_tools is None else tuple(row.published_tools),
        )
    return list(out.values())


def build_headers(cfg: UpstreamConfig, caller_auth: str, ident: dict[str, str] | None = None) -> dict[str, str]:
    """按服务配置组装出站头。注意：凭据只在内存中拼装，绝不记录。"""
    headers = {"Content-Type": "application/json"}
    if cfg.auth_type == "passthrough":
        if caller_auth:
            headers["Authorization"] = caller_auth
    elif cfg.auth_type == "bearer":
        if cfg.secret:
            headers["Authorization"] = f"Bearer {cfg.secret}"
    elif cfg.auth_type == "header":
        if cfg.secret:
            headers[cfg.header_name or "Authorization"] = cfg.secret
    # none：不带头
    for k, v in (ident or {}).items():
        if v:
            headers[k] = v
    return headers


class ToolRegistry:
    def __init__(self, *, timeout_s: float = 15.0, ttl_s: float = 30.0) -> None:
        # 失败冷却：上游挂了就 10 秒内不再打它。
        # 没有这个，广场页每次刷新都要等每个挂掉的上游超时一次（实测单次 4s+）。
        self._fail_at: dict[str, tuple[tuple[str, dict[str, str]], float]] = {}
        self._fail_ttl = 10.0
        self._timeout = timeout_s
        self._ttl = ttl_s
        # 缓存必须按上游分开：否则一次"单服务强制刷新"就会把其它上游的工具从缓存里抹掉，
        # 表现为广场里某些服务的工具数突然变成 0。
        self._cache: dict[str, tuple[tuple[str, dict[str, str]], float, list[RemoteTool]]] = {}

    async def check_connection(
        self, cfg: UpstreamConfig, caller_auth: str, ident: dict[str, str], *, cached: bool = False
    ) -> tuple[str, str, str, list[RemoteTool]]:
        headers = build_headers(cfg, "", None) if cfg.rest_tool else build_headers(cfg, caller_auth, ident)
        now = time.monotonic()
        hit = _PROBE_CACHE.get(cfg.name)
        if cached and hit and hit[0] == cfg and hit[1] == headers and now - hit[2] < _PROBE_TTL_S:
            return hit[3]
        if cfg.rest_tool is not None:
            status, version, error = await probe_rest(cfg.endpoint, cfg.rest_tool, headers, cfg.timeout_s)
            result = (status, version, error, [cfg.configured_tool()])
            _PROBE_CACHE[cfg.name] = (cfg, headers, now, result)
            return result
        status, version, error = await probe_detail(cfg, caller_auth)
        tools: list[RemoteTool] = []
        if status == "online":
            try:
                tools = await self.discover(cfg, caller_auth, ident)
                self._cache[cfg.name] = ((cfg.endpoint, headers), now, tools)
                self._fail_at.pop(cfg.name, None)
            except PermissionError:
                status, error = "offline", "工具发现鉴权失败"
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                reason = "鉴权失败" if code in (401, 403) else "工具发现失败"
                status, error = "offline", f"HTTP {code}：{reason}"
            except (httpx.RequestError, RuntimeError, ValueError, TypeError, AttributeError):
                status, error = "offline", "工具发现失败，请检查连接和 MCP 响应格式"
        result = (status, version, error, tools)
        _PROBE_CACHE[cfg.name] = (cfg, headers, now, result)
        return result

    async def discover(self, cfg: UpstreamConfig, caller_auth: str, ident: dict[str, str] | None) -> list[RemoteTool]:
        payload = {"jsonrpc": "2.0", "id": uuid.uuid4().hex[:8], "method": "tools/list"}
        # 广场/工具清单是"给人看的页面"，不能等满 15 秒；
        # 真正的工具调用走另一条路径，这里只限制"发现阶段"
        timeout = min(cfg.timeout_s or self._timeout, 1.5)
        async with httpx.AsyncClient(timeout=timeout) as client:
            headers = build_headers(cfg, caller_auth, ident)
            resp = await client.post(cfg.endpoint, json=payload, headers=headers)
        if resp.is_redirect:
            # 典型场景：RuoYi/SSO 拦截了 /mcp，重定向到登录页 → 必须先放行匿名访问
            raise RuntimeError("工具发现请求被重定向")
        resp.raise_for_status()
        data = resp.json()
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict) and error.get("code") == -32001:
            raise PermissionError("工具发现鉴权失败")
        result = data.get("result") if isinstance(data, dict) else None
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            raise RuntimeError("上游未返回工具清单")
        tools: list[RemoteTool] = []
        for t in result["tools"]:
            annotations = t.get("annotations") or {}
            # fail-closed：没有明确声明 readOnlyHint 就当写操作
            risk = "read" if annotations.get("readOnlyHint") is True else "write"
            tools.append(
                RemoteTool(
                    name=str(t.get("name") or ""),
                    description=str(t.get("description") or ""),
                    input_schema=t.get("inputSchema") or {},
                    risk=risk,
                    upstream=cfg.name,
                )
            )
        return tools

    async def list(
        self,
        upstreams: list[UpstreamConfig],
        caller_auth: str = "",
        ident: dict[str, str] | None = None,
        *,
        force: bool = False,
    ) -> list[RemoteTool]:
        now = time.monotonic()
        merged: list[RemoteTool] = []
        seen: dict[str, str] = {}
        rest_connections = {cfg.name for cfg in upstreams if cfg.rest_tool is not None}
        collisions: set[str] = set()

        # 并发抓取：串行时一个挂掉的上游会把整页拖住（实测 4s+）
        async def _one(cfg: UpstreamConfig) -> tuple[UpstreamConfig, list[RemoteTool] | None]:
            if cfg.rest_tool is not None:
                return cfg, [cfg.configured_tool()]
            headers = build_headers(cfg, caller_auth, ident)
            cache_scope = (cfg.endpoint, headers)
            hit = self._cache.get(cfg.name)
            previous = hit if hit and hit[0] == cache_scope else None
            if not force and previous and now - previous[1] < self._ttl:
                return cfg, previous[2]
            failure = self._fail_at.get(cfg.name)
            if not force and failure and failure[0] == cache_scope and now - failure[1] < self._fail_ttl:
                return cfg, (previous[2] if previous else None)
            try:
                tools = await self.discover(cfg, caller_auth, ident)
                self._cache[cfg.name] = (cache_scope, now, tools)
                self._fail_at.pop(cfg.name, None)
                return cfg, tools
            except Exception as exc:
                self._fail_at[cfg.name] = (cache_scope, now)
                log.warning("上游不可用 server=%s err=%s", cfg.name, type(exc).__name__)
                # 失败时保留上一次成功的快照，避免广场瞬间"清零"
                return cfg, (previous[2] if previous and not force else None)

        results = await asyncio.gather(*(_one(c) for c in upstreams), return_exceptions=True)
        for item in results:
            if isinstance(item, BaseException) or item is None:
                continue
            cfg, tools = item
            for t in tools or []:
                if cfg.published_tools is not None and t.name not in cfg.published_tools:
                    continue
                if t.name in seen:
                    if cfg.name in rest_connections or seen[t.name] in rest_connections:
                        collisions.add(t.name)
                    log.error("工具名冲突：%s 同时出现在上游 %s 与 %s，已忽略后者", t.name, seen[t.name], cfg.name)
                    continue
                seen[t.name] = cfg.name
                merged.append(t)
        return [tool for tool in merged if tool.name not in collisions]

    async def find(
        self,
        upstreams: list[UpstreamConfig],
        tool_name: str,
        caller_auth: str = "",
        ident: dict[str, str] | None = None,
    ) -> RemoteTool | None:
        """执行前必须拿到**新鲜**的风险判定：绝不因为缓存把 write 当 read 放行。"""
        for t in await self.list(upstreams, caller_auth, ident, force=True):
            if t.name == tool_name:
                return t
        return None


_PROBE_CACHE: dict[str, tuple[UpstreamConfig, dict[str, str], float, tuple[str, str, str, list[RemoteTool]]]] = {}
_PROBE_TTL_S = 8.0


def clear_probe_cache() -> None:
    """清空探测缓存。

    什么时候要清：
      * 管理员改了上游地址/凭据（否则 8 秒内还看到旧状态）
      * 测试之间（同一进程内复用同名上游，缓存会串）
    """
    _PROBE_CACHE.clear()


async def probe_detail(cfg: UpstreamConfig, caller_auth: str = "") -> tuple[str, str, str]:
    """健康探测，带上失败原因（给管理端"测试连接"用）。

    返回 (online|offline, 版本号, 说明)。
    说明对踩坑极有价值，例如：
      * "上游返回 302 重定向到 ...sso/server/login" → /mcp 没放行匿名访问
      * "HTTP 401" → 凭据被拒
      * "响应非 JSON" → 路径不对，打到了别的东西
    """
    payload = {"jsonrpc": "2.0", "id": uuid.uuid4().hex[:8], "method": "initialize", "params": {}}
    try:
        async with httpx.AsyncClient(timeout=min(1.2, cfg.timeout_s)) as client:
            resp = await client.post(cfg.endpoint, json=payload, headers=build_headers(cfg, caller_auth))
            if resp.is_redirect:
                return (
                    "offline",
                    "",
                    f"HTTP {resp.status_code}：端点发生重定向",
                )
            if resp.status_code >= 400:
                reason = "鉴权失败" if resp.status_code in (401, 403) else "端点请求失败"
                return "offline", "", f"HTTP {resp.status_code}：{reason}"
            try:
                body = resp.json()
            except ValueError:
                return "offline", "", "响应不是 JSON，请检查端点和协议"
            result = body.get("result") if isinstance(body, dict) else None
            error = body.get("error") if isinstance(body, dict) else None
            if isinstance(error, dict) and error.get("code") == -32001:
                return "offline", "", "MCP 初始化鉴权失败"
            if not isinstance(result, dict):
                return "offline", "", "上游未返回有效的 MCP 初始化结果"
            info = result.get("serverInfo") or {}
            return "online", str(info.get("version") or ""), ""
    except Exception as exc:
        return "offline", "", f"连接失败（{type(exc).__name__}）"
