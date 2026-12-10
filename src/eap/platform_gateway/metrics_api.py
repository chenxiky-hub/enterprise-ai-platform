"""监控指标聚合接口：按 应用×Agent×模型 归因的窗口指标。

为什么单独一个接口而不是塞进 usage：
    usage 回答"这段时间花了多少"，metrics 回答"现在服务正不正常"。
    后者要的是分钟级窗口 + 分位数 + 错误率，与账单聚合的字段和粒度都不同。

口径与告警引擎共用同一份实现（window_metrics.aggregate）：
    页面和告警各算各的，迟早对不上——用户问"哪个是真的"。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.observability import window_metrics
from eap.security.rbac import Identity, require_permission

router = APIRouter(prefix="/v1/admin/metrics", tags=["metrics"])

# 窗口白名单：不开放任意秒数——太小的窗口抖动大，太大的窗口失去"现在"的含义
WINDOWS = (60, 300, 900, 3600, 21600, 86400)


def _parse_window(window: int) -> int:
    if window not in WINDOWS:
        from eap.errors import InvalidRequest

        raise InvalidRequest(f"window 只支持 {WINDOWS}")
    return window


@router.get("/summary")
async def metrics_summary(
    window: int = Query(default=300, description="统计窗口秒数"),
    group_by: str = Query(default="model", description="分组维度，逗号分隔：app,agent,model,vendor,source,entry"),
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(require_permission("admin:usage:read")),
) -> dict[str, Any]:
    """窗口内按维度分组的 QPS / P95 / 错误率 / 单位成本。"""
    window = _parse_window(window)
    dims = [d.strip() for d in group_by.split(",") if d.strip()]
    if not set(dims) <= set(window_metrics.DIMS):
        from eap.errors import InvalidRequest

        raise InvalidRequest(f"group_by 只支持 {window_metrics.DIMS}")
    return await window_metrics.grouped_snapshot(session, window_s=window, dims=dims)
