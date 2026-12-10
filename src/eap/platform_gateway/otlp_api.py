"""OTLP/HTTP 接收端：收 Dify（以及任何 OTel SDK）推来的 span。

为什么值得自己做一个接收端，而不是接 Langfuse/Phoenix：
  * 数据不出公司（Langfuse 云要外网，Phoenix 也要另起一套）
  * 和工作流调用在同一个库里，链路页可以并排看，不用在两个系统之间跳

协议事实（对着 Dify 1.9 源码核对过）：
  Dify 的 Phoenix 集成用 `HttpOTLPSpanExporter`，
  POST `{endpoint}/v1/traces`，**protobuf** 编码，头里带 `authorization: Bearer <api_key>`。
  所以这里必须能吃 protobuf，不能只收 JSON。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import ExternalSpan
from eap.errors import Unauthenticated
from eap.security.rbac import require_permission
from eap.settings import get_settings

log = logging.getLogger(__name__)

router = APIRouter(tags=["otlp"])

# OTLP 的 status.code：0=UNSET 1=OK 2=ERROR
_STATUS = {0: "unset", 1: "ok", 2: "error"}
_KIND = {0: "", 1: "internal", 2: "server", 3: "client", 4: "producer", 5: "consumer"}


def _attr_value(v: Any) -> Any:
    """AnyValue → Python 原生值。只取我们展示需要的类型。"""
    kind = v.WhichOneof("value")
    if kind == "string_value":
        return v.string_value
    if kind == "bool_value":
        return v.bool_value
    if kind == "int_value":
        return v.int_value
    if kind == "double_value":
        return v.double_value
    if kind == "array_value":
        return [_attr_value(x) for x in v.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _attr_value(kv.value) for kv in v.kvlist_value.values}
    return None


def _attrs(pairs: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for kv in pairs:
        out[kv.key] = _attr_value(kv.value)
    return out


def _parse_protobuf(body: bytes) -> list[dict[str, Any]]:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    req = ExportTraceServiceRequest()
    req.ParseFromString(body)

    rows: list[dict[str, Any]] = []
    for rs in req.resource_spans:
        resource_attrs = _attrs(rs.resource.attributes) if rs.resource else {}
        service = resource_attrs.get("service.name", "") or ""
        for ss in rs.scope_spans:
            for sp in ss.spans:
                rows.append(_row_from_proto(sp, service, resource_attrs))
    return rows


def _row_from_proto(sp: Any, service: str, resource_attrs: dict[str, Any]) -> dict[str, Any]:
    st = sp.status
    code = getattr(st, "code", 0) if st else 0
    return {
        "trace_id": sp.trace_id.hex() if sp.trace_id else "",
        "span_id": sp.span_id.hex() if sp.span_id else "",
        "parent_span_id": sp.parent_span_id.hex() if sp.parent_span_id else "",
        "name": sp.name or "",
        "service": service,
        "kind": _KIND.get(getattr(sp, "kind", 0), ""),
        "start_ns": int(sp.start_time_unix_nano or 0),
        "end_ns": int(sp.end_time_unix_nano or 0),
        "status": _STATUS.get(code, "unset"),
        "attributes": {
            **_attrs(sp.attributes),
            "_resource": resource_attrs,
            "_status_message": getattr(st, "message", "") if st else "",
        },
    }


def _parse_json(body: bytes) -> list[dict[str, Any]]:
    """OTLP/JSON（部分 SDK 用这个；Dify 不用，但收着不亏）。"""
    data = json.loads(body or b"{}")
    rows: list[dict[str, Any]] = []
    for rs in data.get("resourceSpans") or data.get("resource_spans") or []:
        rattrs = {
            kv.get("key"): next(iter(kv.get("value", {}).values())) if kv.get("value") else None
            for kv in (rs.get("resource") or {}).get("attributes") or []
        }
        service = rattrs.get("service.name") or ""
        for ss in rs.get("scopeSpans") or rs.get("scope_spans") or []:
            for sp in ss.get("spans") or []:
                attrs: dict[str, Any] = {}
                for kv in sp.get("attributes") or []:
                    val = kv.get("value") or {}
                    attrs[kv.get("key")] = next(iter(val.values()), None) if val else None
                status = (sp.get("status") or {}).get("code")
                rows.append(
                    {
                        "trace_id": sp.get("traceId") or sp.get("trace_id") or "",
                        "span_id": sp.get("spanId") or sp.get("span_id") or "",
                        "parent_span_id": sp.get("parentSpanId") or sp.get("parent_span_id") or "",
                        "name": sp.get("name") or "",
                        "service": service,
                        "kind": str(sp.get("kind") or "").lower(),
                        "start_ns": int(sp.get("startTimeUnixNano") or sp.get("start_time_unix_nano") or 0),
                        "end_ns": int(sp.get("endTimeUnixNano") or sp.get("end_time_unix_nano") or 0),
                        "status": {"0": "unset", "1": "ok", "2": "error"}.get(str(status), "unset"),
                        "attributes": {**attrs, "_resource": rattrs},
                    }
                )
    return rows


def _check_token(request: Request) -> None:
    """可选共享令牌。OTLP 没有标准鉴权，用自定头最省事。"""
    expected = get_settings().otlp.token
    if not expected:
        return
    got = request.headers.get("x-eap-otlp-token", "")
    if got != expected:
        raise Unauthenticated("OTLP 令牌不正确")


@router.post("/v1/traces")
async def ingest_traces(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Response:
    _check_token(request)
    body = await request.body()
    ctype = (request.headers.get("content-type") or "").lower()

    try:
        rows = _parse_json(body) if "json" in ctype else _parse_protobuf(body)
    except Exception as exc:
        log.warning("OTLP 解析失败 ctype=%s len=%s err=%s", ctype, len(body), exc)
        return Response(status_code=400, content=b"bad otlp payload", media_type="text/plain")

    if not rows:
        return Response(status_code=200, content=b"{}", media_type="application/json")

    source = (request.headers.get("x-eap-otlp-source") or "dify")[:32]
    trace_ids = {r["trace_id"] for r in rows if r["trace_id"]}

    # 同一 trace 重推时以新数据为准：Dify 是 SimpleSpanProcessor，逐 span 推送，
    # 用 (trace_id, span_id) 覆盖而不是堆积，否则链路里会出现重复节点。
    existing = {
        (r.trace_id, r.span_id): r
        for r in (await session.execute(select(ExternalSpan).where(ExternalSpan.trace_id.in_(trace_ids)))).scalars()
    }

    for row in rows:
        if not row["trace_id"] or not row["span_id"]:
            continue
        key = (row["trace_id"], row["span_id"])
        if key in existing:
            obj = existing[key]
            obj.name = row["name"][:200]
            obj.start_ns = row["start_ns"]
            obj.end_ns = row["end_ns"]
            obj.status = row["status"]
            obj.attributes = row["attributes"]
            continue
        session.add(ExternalSpan(source=source, **row))

    await session.commit()
    log.info("OTLP 接收 %s 个 span（%s 条 trace，来源 %s）", len(rows), len(trace_ids), source)
    return Response(status_code=200, content=b"{}", media_type="application/json")


@router.delete("/v1/traces/{trace_id}")
async def drop_trace(
    trace_id: str,
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:read")),
) -> dict:
    """清掉一条外部链路（调试用；正常靠保留策略）"""
    res = await session.execute(delete(ExternalSpan).where(ExternalSpan.trace_id == trace_id))
    await session.commit()
    return {"deleted": res.rowcount or 0}
