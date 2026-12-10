"""能力目录：让别人知道"有什么能调、怎么调、什么时候变"。

为什么需要它（TD-073）：
    没有目录，每个接入方都要来问你一遍"你们有哪些模型/工具/知识库"，
    问完还不一定对；目录化之后，"有什么"是接口返回的事实，不是人的记忆。

三个设计取舍：

1. **目录本身带版本号 + etag**，支持 `If-None-Match` 返回 304。
   接入方可以低成本轮询"契约变了没有"，而不是靠群里喊一声。
2. **只描述"能调什么"，不描述"怎么实现"**：
   目录里不放内部表名、不放代码路径，避免把内部结构变成对外承诺。
3. **版本号变更规则写死**：
   新增能力 → minor（1.0 → 1.1）；删除/改签名 → major（1.0 → 2.0）。
   这条写在这里，是为了防止后来的人随手改格式而不改版本。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.db.base import get_session
from eap.db.models import AgentDef, AgentVersion, DifyApp, KbBase, McpServer, ModelEntry, ModelVendor
from eap.security import Identity, get_identity

router = APIRouter(prefix="/v1", tags=["catalog"])

# 契约版本：结构性变更必须动这个号
CATALOG_VERSION = "1.0.0"

CATALOG_CHANGELOG = [
    {
        "version": "1.0.0",
        "date": "2026-11-03",
        "note": "首个能力目录：模型 / 工具 / 知识库 / 工作流 / Agent / 关键端点",
    },
]

# 接入方最常用的端点（不是全部 117 个）：目录给"够用的那份"，完整清单在 /openapi.json
KEY_ENDPOINTS = [
    {"method": "POST", "path": "/v1/chat/completions", "purpose": "OpenAI 兼容对话（流式/非流式）"},
    {"method": "POST", "path": "/v1/messages", "purpose": "Anthropic 兼容对话（Claude Code 等）"},
    {"method": "POST", "path": "/v1/kb/search", "purpose": "知识库检索（返回片段与分数）"},
    {"method": "POST", "path": "/v1/mcp/tools/call", "purpose": "调用已授权工具"},
    {"method": "GET", "path": "/v1/models", "purpose": "可用模型列表（OpenAI 兼容）"},
    {"method": "GET", "path": "/v1/catalog", "purpose": "本能力目录"},
]


async def _build(session: AsyncSession) -> dict[str, Any]:
    vendors = {v.id: v for v in (await session.execute(select(ModelVendor))).scalars().all()}
    models = (await session.execute(select(ModelEntry).order_by(ModelEntry.id))).scalars().all()
    servers = (await session.execute(select(McpServer).order_by(McpServer.name))).scalars().all()
    bases = (await session.execute(select(KbBase).order_by(KbBase.created_at))).scalars().all()
    workflows = (await session.execute(select(DifyApp))).scalars().all()
    agents = (await session.execute(select(AgentDef))).scalars().all()
    # 版本按 agent_name 关联（agent_versions.agent_name → agent_defs.name），
    # 不是按 id：版本快照要能在 Agent 被改名/重建后仍然对得上名字。
    published = {
        v.agent_name: v.version
        for v in (
            await session.execute(select(AgentVersion).where(AgentVersion.status == "published"))
        ).scalars().all()
    }

    return {
        "catalog_version": CATALOG_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "platform": {
            "name": "企业 AI 平台",
            "api_base": "/v1",
            "auth": "Bearer <虚拟 Key>（由应用负责人在「应用」页签发）",
            "docs": "docs/CATALOG.md",
        },
        "sections": {
            "models": [
                {
                    "id": m.id,
                    "label": m.label or m.id,
                    "vendor": vendors[m.vendor_id].name if m.vendor_id in vendors else m.vendor_id,
                    "model_name": m.model_name,
                }
                for m in models
            ],
            "tools": [
                {
                    "server": s.name,
                    "name": s.display_name or s.name,
                    "category": getattr(s, "category", "") or "",
                    "docs": getattr(s, "docs_url", "") or "",
                }
                for s in servers
            ],
            "knowledge": [
                {
                    "id": b.id,
                    "name": b.name,
                    "mode": b.retrieval_mode,
                    "docs": getattr(b, "docs", 0) or 0,
                    "chunks": getattr(b, "chunks", 0) or 0,
                }
                for b in bases
            ],
            "workflows": [
                {"id": w.id, "name": w.name, "enabled": bool(w.enabled)} for w in workflows
            ],
            "agents": [
                {
                    "id": a.name,
                    "name": a.display_name or a.name,
                    "role": a.role,
                    "published_version": published.get(a.name, ""),
                }
                for a in agents
            ],
            "endpoints": KEY_ENDPOINTS,
        },
        "changelog": CATALOG_CHANGELOG,
        # 版本变更规则是对外承诺的一部分，写进目录里，避免"悄悄改"
        "versioning": "新增能力 → minor；删除或改签名 → major；每次变更同步 changelog",
    }


def _etag(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload["sections"], ensure_ascii=False, sort_keys=True).encode()
    # ETag 按 RFC 9110 必须是带引号的字符串；不带引号时客户端可能不认这段缓存标识
    return 'W/"' + hashlib.sha256(raw).hexdigest()[:24] + '"'


@router.get("/catalog")
async def catalog(
    request: Request,
    response: Response,
    identity: Identity = Depends(get_identity),
    session: AsyncSession = Depends(get_session),
) -> Any:
    payload = await _build(session)
    tag = _etag(payload)
    payload["etag"] = tag
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304)
    response.headers["ETag"] = tag
    response.headers["Cache-Control"] = "no-cache"  # 允许缓存但必须回源校验
    return payload


@router.get("/catalog/version")
async def catalog_version(
    identity: Identity = Depends(get_identity),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """轻量版：只回版本与各项数量，接入方可以用它做低成本轮询。"""
    payload = await _build(session)
    s = payload["sections"]
    return {
        "catalog_version": payload["catalog_version"],
        "etag": _etag(payload),
        "counts": {k: len(v) for k, v in s.items() if isinstance(v, list)},
    }
