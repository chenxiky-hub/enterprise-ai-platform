"""链路追踪接口。

权限用 `admin:model:read`（现成的"看用量"权限）：链路里有 prompt 片段，
本质上和用量是同一级别的敏感数据，不该再多造一个权限码让管理员两头授。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.errors import InvalidRequest, NotFound
from eap.observability.traces import layer_stats, paged_traces_cursor, trace_detail
from eap.security.rbac import require_permission
from eap.settings import get_settings

router = APIRouter(tags=["traces"])


@router.get("/v1/admin/traces")
async def traces(
    days: int = Query(default=7, ge=1, le=90),
    limit: int = Query(default=50, ge=1, le=200),
    before: str = Query(default="", description="游标时间：上一页最后一条的最近活动时间（ISO）"),
    before_id: str = Query(default="", description="游标 id：上一页最后一条的 trace_id（同刻多条时用）"),
    only_error: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:read")),
) -> dict:
    """链路列表（按开始时间倒序）。

    返回三件事，避免"50 条"被误读成"一共只有 50 条"：
      count  本页条数
      total  时间窗口内的真实总数
      has_more 是否还有下一页
    """
    cursor = None
    if before:
        try:
            cursor = datetime.fromisoformat(before)
        except ValueError:
            raise InvalidRequest("before 必须是 ISO 时间（上一页最后一条的 started_at）") from None

    items, total, next_before, next_id = await paged_traces_cursor(
        session, days=days, limit=limit, before=cursor, before_id=before_id
    )
    if only_error:
        # 只在"本页"上筛，不改总数口径（总数是窗口内全部链路）
        items = [x for x in items if x.get("status") == "error"]
    return {
        "days": days,
        "count": len(items),
        "total": total,
        "has_more": next_before is not None,
        "next_before": next_before.isoformat() if next_before else "",
        "next_id": next_id,
        "items": items,
    }


@router.get("/v1/admin/traces/stats")
async def stats(
    days: int = Query(default=1, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:read")),
) -> dict:
    """按层统计，回答"哪一层在出错"。"""
    return await layer_stats(session, days=days)


@router.get("/v1/admin/content/stats")
async def content_stats(
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:trace:content")),
) -> dict:
    """内容留存概况：多少条、多大、最早一条。"""
    from eap.observability.content import stats

    out = await stats(session)
    out["keep_days"] = get_settings().content.keep_days
    return out


@router.post("/v1/admin/content/purge")
async def content_purge(
    days: int = Query(default=0, ge=0, le=3650),
    dry_run: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:trace:content")),
) -> dict:
    """按保留期删除内容。days=0 表示用配置值。"""
    from eap.observability.content import purge

    keep = days or get_settings().content.keep_days
    if dry_run:
        from sqlalchemy import func, select

        from eap.db.models import LlmContent

        cutoff = datetime.now(UTC) - timedelta(days=keep)
        n = (
            await session.execute(select(func.count()).select_from(LlmContent).where(LlmContent.created_at < cutoff))
        ).scalar() or 0
        return {"dry_run": True, "would_delete": int(n), "keep_days": keep}
    return {"deleted": await purge(session, keep_days=keep), "keep_days": keep}


@router.post("/v1/admin/traces/{trace_id}/sync-dify")
async def sync_dify_nodes(
    trace_id: str,
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:read")),
) -> dict:
    """手动补一次 Dify 节点明细（自动回填失败时用）。"""
    from sqlalchemy import select

    from eap.db.models import AuditLog
    from eap.observability.dify_nodes import backfill_nodes
    from eap.servers.dify.console import DifyConsoleClient
    from eap.settings import get_settings

    rows = (await session.execute(select(AuditLog).where(AuditLog.trace_id == trace_id))).scalars().all()
    run_ids = [
        str((r.detail or {}).get("workflow_run_id"))
        for r in rows
        if isinstance(r.detail, dict) and (r.detail or {}).get("workflow_run_id")
    ]
    if not run_ids:
        return {"synced": 0, "reason": "该链路没有 dify.workflow_run 调用"}

    client = DifyConsoleClient(get_settings().dify)
    total = 0
    for rid in run_ids:
        total += await backfill_nodes(session, client, run_id=rid, eap_trace_id=trace_id)
    return {"synced": total, "runs": run_ids}


@router.get("/v1/admin/traces/{trace_id}")
async def detail(
    trace_id: str,
    session: AsyncSession = Depends(get_session),
    identity=Depends(require_permission("admin:model:read")),
) -> dict:
    """链路详情。

    **内容默认不下发**：能看链路（谁、什么模型、多少 token）和能看别人问了什么，
    是两件敏感度不同的事。只有拿到 `admin:trace:content` 才返回原文。
    """
    from eap.security.rbac import load_grants, matches

    grants, is_super = await load_grants(session, identity.user_id)
    allow_content = is_super or matches(grants, "admin:trace:content")
    from eap.observability.traces import resolve_trace_id

    full = await resolve_trace_id(session, trace_id)
    out = await trace_detail(session, full, with_content=allow_content)
    if not out.get("spans") and not out.get("contents"):
        # 空壳最容易误导人：显示"链路存在但什么都没有"
        raise NotFound(f"未找到链路 {trace_id}（ID 可能被截断，请复制完整 32 位）")
    out["trace_id"] = full
    out["resolved_from"] = trace_id if full != trace_id else ""
    out["content_visible"] = allow_content
    return out
