"""Agent 版本：快照、发布、回滚、对比。

三条不变量（破坏任何一条，证据链就断了）：

1. **版本不可变**：一旦生成，快照永不修改。改配置 = 生成新版本。
2. **同一时刻只有一个 published**：编排只认 published 快照，不认"实时那一行"。
3. **回滚不是指针回退**：回滚 = 用旧快照生成一个新版本并发布。
   这样时间轴永远是线性的，"v5 是回滚自 v3 得到的"有据可查。

为什么编排必须读快照而不是当前行：
  如果运行时读的是 `agent_defs` 当前值，那么"改了提示词以后，之前跑过的任务
  按现在的口径被重新解读"——历史不可复现，审计也就无从谈起。
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.models import AgentDef, AgentVersion

log = logging.getLogger(__name__)

# 影响行为的字段（进快照）；展示/开关类字段（sort_order、enabled）不进
SNAPSHOT_FIELDS: tuple[str, ...] = (
    "display_name",
    "role",
    "description",
    "system_prompt",
    "allowed_tools",
    "max_rounds",
)


def snapshot_of(agent: AgentDef) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field in SNAPSHOT_FIELDS:
        value = getattr(agent, field, None)
        if field == "allowed_tools" and isinstance(value, str):
            try:
                value = json.loads(value or "[]")
            except json.JSONDecodeError:
                value = []
        out[field] = value
    return out


def hash_snapshot(snapshot: dict[str, Any]) -> str:
    raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def latest_version(session: AsyncSession, agent_name: str) -> AgentVersion | None:
    rows = (
        (
            await session.execute(
                select(AgentVersion)
                .where(AgentVersion.agent_name == agent_name)
                .order_by(AgentVersion.version.desc())
                .limit(1)
            )
        )
        .scalars()
        .all()
    )
    return rows[0] if rows else None


async def create_version(
    session: AsyncSession,
    agent: AgentDef,
    *,
    note: str = "",
    created_by: str = "",
) -> tuple[AgentVersion | None, bool]:
    """按当前配置生成一个草稿版本。返回 (版本, 是否新建)。

    内容与上一版完全相同 → 不新建（返回已有版本 + created=False）。
    这样"点保存但没改东西"不会污染版本历史。
    """
    snapshot = snapshot_of(agent)
    digest = hash_snapshot(snapshot)
    last = await latest_version(session, agent.name)
    if last is not None and last.content_hash == digest:
        return last, False

    next_no = (last.version if last else 0) + 1
    row = AgentVersion(
        id=f"agv_{agent.name}_{next_no}",
        agent_name=agent.name,
        version=next_no,
        snapshot=snapshot,
        content_hash=digest,
        note=(note or "")[:300],
        status="draft",
        created_by=created_by,
    )
    session.add(row)
    await session.commit()
    log.info("Agent %s 生成版本 v%d（by %s）", agent.name, next_no, created_by or "-")
    return row, True


async def publish(session: AsyncSession, agent: AgentDef, version_no: int) -> AgentVersion:
    """发布某一版：把它设为 published，其余置 archived，Agent 指针指向它。"""
    row = (
        await session.execute(
            select(AgentVersion).where(
                AgentVersion.agent_name == agent.name, AgentVersion.version == version_no
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise ValueError(f"版本不存在：{agent.name} v{version_no}")

    await session.execute(
        update(AgentVersion)
        .where(AgentVersion.agent_name == agent.name, AgentVersion.version != version_no)
        .values(status="archived")
    )
    row.status = "published"
    agent.published_version = version_no
    await session.commit()
    log.info("Agent %s 发布版本 v%d", agent.name, version_no)
    return row


async def rollback(session: AsyncSession, agent: AgentDef, version_no: int, *, created_by: str = "") -> AgentVersion:
    """回滚：用旧快照生成**新版本**并发布（时间轴保持线性）。"""
    src = (
        await session.execute(
            select(AgentVersion).where(
                AgentVersion.agent_name == agent.name, AgentVersion.version == version_no
            )
        )
    ).scalar_one_or_none()
    if src is None:
        raise ValueError(f"版本不存在：{agent.name} v{version_no}")

    last = await latest_version(session, agent.name)
    next_no = (last.version if last else 0) + 1
    row = AgentVersion(
        id=f"agv_{agent.name}_{next_no}",
        agent_name=agent.name,
        version=next_no,
        snapshot=dict(src.snapshot),
        content_hash=src.content_hash,
        note=f"回滚自 v{version_no}",
        status="draft",
        created_by=created_by,
    )
    session.add(row)
    await session.commit()
    return await publish(session, agent, next_no)


async def published_snapshot(session: AsyncSession, agent_name: str) -> tuple[dict[str, Any] | None, int]:
    """取生效中的快照。返回 (snapshot, version)；未发布返回 (None, 0)。"""
    rows = (
        (
            await session.execute(
                select(AgentVersion).where(
                    AgentVersion.agent_name == agent_name, AgentVersion.status == "published"
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return None, 0
    row = rows[0]
    return dict(row.snapshot), row.version


def diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """字段级对比：只返回变化的字段（提示词整段太长，界面上按字段折叠展示）。"""
    out: list[dict[str, Any]] = []
    for field in SNAPSHOT_FIELDS:
        a, b = before.get(field), after.get(field)
        if a != b:
            out.append({"field": field, "before": a, "after": b})
    return out
