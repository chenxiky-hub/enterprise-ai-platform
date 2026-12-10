"""把 Dify 的节点明细回填成我们的 span，并挂到发起它的那条链路下面。

两条链怎么合成一条：
  平台调 `dify.workflow_run` 时，工具结果里带 `workflow_run_id`；
  我们用这个 id 去 Dify 控制台取 `node_executions`，写进 `cx_eap_external_spans`，
  并在 attributes 里记 `eap_trace_id`（我们自己那条链路的 id）。
  链路详情据此把节点挂到对应的工具调用下面。

为什么 source 用 `dify-nodes`：
  区分"OTLP 推来的"和"我们回填的"。回填的节点属于某条已有链路，
  不该在链路列表里再算一条独立链路，列表查询按 source 过滤掉。
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import ExternalSpan
from eap.servers.dify.console import DifyConsoleClient

log = logging.getLogger(__name__)

SOURCE_NODES = "dify-nodes"


def _span_id(seed: str) -> str:
    """把 Dify 的 uuid 压成 16 位 hex（OTel span_id 的长度），保证同一节点稳定可覆盖。"""
    return hashlib.sha256(seed.encode()).hexdigest()[:16]


def _ts(v: Any) -> int:
    """Dify 时间字段（秒级浮点 / ISO 串）→ Unix 纳秒。"""
    if not v:
        return 0
    try:
        if isinstance(v, int | float):
            return int(float(v) * 1e9)
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp() * 1e9)
    except Exception:
        return 0


def _minutes(v: Any) -> int:
    try:
        return int(float(v or 0) * 1000)
    except Exception:
        return 0


async def backfill_nodes(
    session: AsyncSession,
    client: DifyConsoleClient,
    *,
    run_id: str,
    eap_trace_id: str,
) -> int:
    """拉一次节点明细并落库。返回写入的节点数。幂等：先删后插。"""
    if not run_id:
        return 0
    nodes = await client.node_executions(run_id)
    if not nodes:
        return 0

    trace_key = f"dify:{run_id}"[:64]

    # node_id → span_id，用于把 predecessor 接成父子
    id_map: dict[str, str] = {}
    for n in nodes:
        nid = str(n.get("node_id") or n.get("id") or "")
        if nid:
            id_map[nid] = _span_id(f"{run_id}:{nid}")

    # 先清掉这次运行已有的节点，避免重复回填堆积
    await session.execute(
        delete(ExternalSpan).where(ExternalSpan.source == SOURCE_NODES, ExternalSpan.trace_id == trace_key)
    )

    written = 0
    for n in nodes:
        nid = str(n.get("node_id") or n.get("id") or "")
        if not nid:
            continue
        meta = n.get("execution_metadata") or {}
        predecessor = str(n.get("predecessor_node_id") or "")
        elapsed_ms = _minutes(n.get("elapsed_time"))
        start = _ts(n.get("created_at"))
        # Dify 的 created_at/finished_at 只到秒，同一秒内的节点差值恒为 0；
        # elapsed_time 才是真实耗时（浮点秒），用它反推结束时间。
        end = (start + elapsed_ms * 1_000_000) if start else _ts(n.get("finished_at"))
        status = "ok" if n.get("status") == "succeeded" else "error"
        title = str(n.get("title") or n.get("node_type") or "")
        session.add(
            ExternalSpan(
                source=SOURCE_NODES,
                trace_id=trace_key,
                span_id=id_map[nid],
                parent_span_id=id_map.get(predecessor, ""),
                name=title[:200],
                service="dify",
                kind=str(n.get("node_type") or ""),
                start_ns=start,
                end_ns=end,
                status=status,
                attributes={
                    "eap_trace_id": eap_trace_id,
                    "workflow_run_id": run_id,
                    "node_type": n.get("node_type"),
                    "index": n.get("index"),
                    "elapsed_ms": elapsed_ms,
                    "tokens": (meta.get("total_tokens") or 0),
                    "prompt_tokens": (meta.get("prompt_tokens") or 0),
                    "completion_tokens": (meta.get("completion_tokens") or 0),
                    "error": n.get("error") or "",
                    "inputs": _brief(n.get("inputs")),
                    "outputs": _brief(n.get("outputs")),
                },
            )
        )
        written += 1

    await session.commit()
    log.info("Dify 节点回填 %s 个（run=%s trace=%s）", written, run_id[:8], eap_trace_id[:8])
    return written


def _brief(v: Any, limit: int = 200) -> str:
    if v is None:
        return ""
    import json

    try:
        s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    except Exception:
        s = str(v)
    return s[:limit]
