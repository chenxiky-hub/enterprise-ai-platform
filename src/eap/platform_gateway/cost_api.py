"""成本账单接口：一个月的钱怎么分到部门 / Agent / 入口 / 模型上。

口径只认 `llm_usage.cost`（写入时结算的事实），不重新按现价算——
否则改一次价，历史账单会跟着变，部门对账就永远对不上。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.errors import InvalidRequest
from eap.observability.cost_bill import GROUP_FIELDS, bill
from eap.security.rbac import require_permission

router = APIRouter(prefix="/v1", tags=["cost"])

SessionDep = Depends(get_session)
CostRead = Depends(require_permission("admin:quota:read"))


@router.get("/admin/cost/bill")
async def get_bill(
    month: str = "",
    group_by: str = "dept",
    identity: Any = CostRead,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    """月度账单。month 形如 2026-11（空=当月），group_by ∈ dept/agent/entry/model/user。"""
    try:
        return await bill(session, month=month, group_by=group_by)
    except ValueError as exc:
        raise InvalidRequest(str(exc), details={"group_by_options": list(GROUP_FIELDS)}) from exc
