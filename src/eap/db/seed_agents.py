"""Agent 种子：多 Agent 协同的初始角色。

设计取舍：**只给真正需要工具的 Agent 配工具**。
delivery_analyst 故意不给工具 —— 它的职责是基于别人的证据做判断，
给了工具它就会自己去查，反而破坏"分工"的意义（也会多花 token）。
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

AGENTS = [
    {
        "name": "purchase_analyst",
        "display_name": "采购单分析",
        "role": "executor",
        "description": "查询采购订单/备货需求的状态、供应商、数量、仓库（需要调 IFS）",
        "system_prompt": (
            "你负责查清采购单据的事实。\n"
            "规则：\n"
            "1. 必须调用工具查证，禁止凭记忆或推测回答。\n"
            "2. 返回结构化的关键字段：单号、状态、供应商、数量、仓库。\n"
            "3. 查不到就明说「未查到」，不要编造。\n"
            "4. 只做事实汇报，不做业务判断（判断交给下游同事）。"
        ),
        "allowed_tools": ["ifs.order_status"],
        "max_rounds": 2,
        "sort_order": 10,
    },
    {
        "name": "delivery_analyst",
        "display_name": "交付风险评估",
        "role": "executor",
        "description": "基于已有事实判断交付风险与后续动作（不查系统，只做分析）",
        "system_prompt": (
            "你负责判断风险。你**没有工具**，只能基于同事给出的证据推理。\n"
            "规则：\n"
            "1. 逐条引用证据，不要新增事实。\n"
            "2. 明确区分「已知」与「未知」，未知的要指出需要补什么数据。\n"
            "3. 给出风险等级（高/中/低）与理由，以及建议的下一步动作。"
        ),
        "allowed_tools": [],
        "max_rounds": 1,
        "sort_order": 20,
    },
]


async def seed_agents(session: AsyncSession) -> None:
    """幂等写入：已存在则跳过，避免覆盖管理员在界面上改过的提示词。"""
    from eap.db.models import AgentDef

    existing = {a.name for a in (await session.execute(select(AgentDef))).scalars().all()}
    created = 0
    for item in AGENTS:
        if item["name"] in existing:
            continue
        session.add(
            AgentDef(
                name=item["name"],
                display_name=item["display_name"],
                role=item["role"],
                description=item["description"],
                system_prompt=item["system_prompt"],
                allowed_tools=json.dumps(item["allowed_tools"], ensure_ascii=False),
                max_rounds=item["max_rounds"],
                sort_order=item["sort_order"],
            )
        )
        created += 1
    await session.flush()
    log.info("seed agents：新增 %d 个", created)
