"""技能接口：让用户"一键把任务模板带进对话"。

技能不是自主 Agent —— 它是**提示词 + 建议工具**的打包，
点了之后进对话、由模型按提示词去调工具。行为可预期、便于审计。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db import get_session
from eap.db.models import Skill
from eap.errors import NotFound
from eap.security import Identity, get_identity

log = logging.getLogger(__name__)
router = APIRouter(tags=["skills"])


def _skill_dict(row: Skill) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name or row.id,
        "description": row.description,
        "category": row.category or "未分类",
        "prompt": row.prompt,
        "tools": row.tools or [],
        "enabled": row.enabled,
        "sort_order": row.sort_order,
    }


@router.get("/v1/skills")
async def list_skills(
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    rows = (
        (
            await session.execute(
                select(Skill).where(Skill.enabled.is_(True)).order_by(Skill.category, Skill.sort_order, Skill.id)
            )
        )
        .scalars()
        .all()
    )
    items = [_skill_dict(r) for r in rows]
    return {
        "count": len(items),
        "categories": sorted({i["category"] for i in items}),
        "items": items,
    }


@router.get("/v1/skills/{skill_id}")
async def get_skill(
    skill_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    identity: Identity = Depends(get_identity),
) -> dict:
    row = await session.get(Skill, skill_id)
    if row is None or not row.enabled:
        raise NotFound(f"技能不存在或已停用: {skill_id}")
    return _skill_dict(row)
