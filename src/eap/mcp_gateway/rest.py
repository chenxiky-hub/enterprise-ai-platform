"""Read-only HTTP tools registered through the MCP gateway."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from eap.errors import UpstreamError, UpstreamUnavailable

_PARAM_NAME = r"^[A-Za-z][A-Za-z0-9_-]{0,63}$"
_MAX_RESPONSE_BYTES = 1024 * 1024


class RestParameter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=_PARAM_NAME)
    query_name: str = Field(default="", pattern=r"^$|^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
    type: Literal["string", "integer", "number", "boolean"] = "string"
    required: bool = False
    description: str = Field(default="", max_length=160)


class RestToolConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=96, pattern=r"^[a-z][a-z0-9_-]*\.[a-z][a-z0-9_-]*$")
    description: str = Field(min_length=1, max_length=512)
    parameters: list[RestParameter] = Field(default_factory=list, max_length=16)
    response_path: str = Field(default="", max_length=255, pattern=r"^$|^[\w-]+(\.[\w-]+)*$")
    health_path: str = Field(default="", max_length=255, pattern=r"^$|^(/[A-Za-z0-9_.~-]+)*/?$")

    @model_validator(mode="after")
    def unique_parameters(self) -> RestToolConfig:
        if len({param.name for param in self.parameters}) != len(self.parameters):
            raise ValueError("工具参数名不能重复")
        if len({param.query_name or param.name for param in self.parameters}) != len(self.parameters):
            raise ValueError("HTTP 查询参数名不能重复")
        return self

    def input_schema(self) -> dict[str, Any]:
        properties = {}
        for param in self.parameters:
            schema: dict[str, Any] = {"type": param.type}
            if param.description:
                schema["description"] = param.description
            if param.type == "string":
                schema["maxLength"] = 1024
            properties[param.name] = schema
        return {
            "type": "object",
            "properties": properties,
            "required": [param.name for param in self.parameters if param.required],
            "additionalProperties": False,
        }


def rest_target_allowed(endpoint: str, allowed_origins: list[str]) -> bool:
    url = httpx.URL(endpoint)
    for entry in allowed_origins:
        try:
            origin = httpx.URL(entry)
        except httpx.InvalidURL:
            continue
        if (
            origin.raw_path == b"/"
            and not origin.userinfo
            and not origin.fragment
            and (url.scheme, url.host, url.port) == (origin.scheme, origin.host, origin.port)
        ):
            return True
    return False


async def probe_rest(
    endpoint: str, config: RestToolConfig, headers: dict[str, str], timeout_s: float
) -> tuple[str, str, str]:
    if not config.health_path:
        return "unknown", "", "未配置健康检查路径，请试用工具验证业务接口"
    url = httpx.URL(endpoint).copy_with(path=config.health_path)
    try:
        async with (
            asyncio.timeout(min(timeout_s, 2.0)),
            httpx.AsyncClient(timeout=timeout_s, trust_env=False) as client,
        ):
            async with client.stream("GET", url, headers=headers) as response:
                status = response.status_code
    except (httpx.HTTPError, TimeoutError):
        return "offline", "", "HTTP 健康检查连接失败"
    if 200 <= status < 300:
        return "online", "", ""
    reason = "鉴权失败" if status in (401, 403) else "健康检查未通过"
    return "offline", "", f"HTTP {status}：{reason}"


async def call_rest(
    endpoint: str, config: RestToolConfig, headers: dict[str, str], timeout_s: float, arguments: dict[str, Any]
) -> dict[str, Any]:
    params = {
        param.query_name or param.name: arguments[param.name] for param in config.parameters if param.name in arguments
    }
    payload = bytearray()
    try:
        async with asyncio.timeout(timeout_s), httpx.AsyncClient(timeout=timeout_s, trust_env=False) as client:
            async with client.stream("GET", endpoint, params=params, headers=headers) as response:
                if response.status_code >= 500:
                    raise UpstreamUnavailable(f"HTTP 工具上游返回 {response.status_code}")
                if not response.is_success:
                    raise UpstreamError(f"HTTP 工具上游返回 {response.status_code}")
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    payload.extend(chunk)
                    if len(payload) > _MAX_RESPONSE_BYTES:
                        raise UpstreamError("HTTP 工具响应超过 1 MiB")
    except (httpx.HTTPError, TimeoutError) as exc:
        raise UpstreamUnavailable("HTTP 工具上游不可达") from exc
    try:
        data = json.loads(payload)
    except (ValueError, UnicodeError) as exc:
        raise UpstreamError("HTTP 工具上游响应不是有效 JSON") from exc
    if config.response_path:
        for part in config.response_path.split("."):
            if not isinstance(data, dict) or part not in data:
                raise UpstreamError(f"HTTP 工具响应缺少配置字段：{config.response_path}")
            data = data[part]
    return {"ok": True, "data": data}
