"""模型目录的运行时装配与缓存。

优先级：**数据库配置 > .env 静态配置**。

- 数据库里有启用的厂商与模型 → 用数据库的（界面可管、可热更）
- 数据库为空（还没人配过）→ 回退到 .env，保证"开箱即用"
- 任何一次写操作后把缓存置空，下次请求重建，无需重启服务
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from eap.chat.models import ModelRegistry, Spec, Vendor
from eap.db import session_scope
from eap.db.models import ModelEntry, ModelVendor
from eap.security.secrets import SecretBox
from eap.settings import Settings

log = logging.getLogger(__name__)


async def load_registry(sm: async_sessionmaker[AsyncSession], settings: Settings) -> ModelRegistry:
    async with session_scope(sm) as s:
        vendors = (await s.execute(select(ModelVendor).where(ModelVendor.enabled.is_(True)))).scalars().all()
        entries = (
            (
                await s.execute(
                    select(ModelEntry)
                    .where(ModelEntry.enabled.is_(True))
                    .order_by(ModelEntry.sort_order, ModelEntry.id)
                )
            )
            .scalars()
            .all()
        )

    if not vendors:
        # 完全没配过 → 回退 .env，保证开箱即用
        log.info("数据库暂无厂商配置，回退到 .env 配置")
        return ModelRegistry(settings)

    enabled_vendor_ids = {v.id for v in vendors}
    box: SecretBox | None = None
    vmap: dict[str, Vendor] = {}
    for v in vendors:
        key = ""
        if v.api_key_ct:
            if box is None:
                box = SecretBox(settings.security.secret_key.get_secret_value())
            key = box.decrypt(v.api_key_ct)
        vmap[v.name] = Vendor(
            name=v.name,
            base_url=v.base_url,
            api_key=key,
            timeout_s=float(v.timeout_s),
            extra_headers=dict(v.extra_headers or {}),
        )

    name_by_id = {v.id: v.name for v in vendors}
    specs = [
        Spec(
            id=e.id,
            vendor=name_by_id[e.vendor_id],
            model=e.model_name,
            label=e.label or e.id,
            aliases=tuple(e.aliases or []),
            reasoning=e.reasoning,
        )
        for e in entries
        if e.vendor_id in enabled_vendor_ids
    ]
    if not specs:
        # 有厂商但没有模型：返回空目录，让界面明确提示去加模型。
        # 之前这里回退 .env，导致"配了 Key 却在回放"，已修。
        return ModelRegistry.from_parts(vmap, [])

    # 默认项优先取数据库里标的（界面「设为默认」），没有才用 .env 的配置
    db_default = next((e.id for e in entries if e.is_default and e.id in {s.id for s in specs}), "")
    wanted_default = db_default or settings.chat.default_model
    try:
        return ModelRegistry.from_parts(vmap, specs, wanted_default)
    except ValueError:
        # 默认模型被停用/删除了：不要因此把服务搞挂，退回第一个可用模型
        log.warning("默认模型 %s 不可用，回退到 %s", wanted_default, specs[0].id)
        return ModelRegistry.from_parts(vmap, specs)


async def get_registry(request: Request) -> ModelRegistry:
    """FastAPI 依赖：带进程内缓存，写操作后置空即重建。"""
    app = request.app
    cached: ModelRegistry | None = getattr(app.state, "model_registry", None)
    if cached is not None:
        return cached
    async with app.state.registry_lock:
        cached = getattr(app.state, "model_registry", None)
        if cached is None:
            cached = await load_registry(app.state.sessionmaker, app.state.settings)
            app.state.model_registry = cached
        return cached


def invalidate_registry(request: Request) -> None:
    request.app.state.model_registry = None


def init_state(app) -> None:
    app.state.model_registry = None
    app.state.registry_lock = asyncio.Lock()
