"""把 .env 里的模型配置同步进数据库（模型目录）。

为什么需要这一步：
  `/v1/models/available` 读的是数据库（`model_vendors` / `model_entries`），
  而 `.env` 里的 `EAP_CHAT__VENDORS` / `MODELS` 只被服务端用来"怎么调模型"。
  新装环境如果不同步，结果就是：**服务起得来、登录也能用，但前端一个模型都没有**——
  看起来像"平台坏了"，其实是目录没初始化。

同步规则（保守，不覆盖人工修改）：
  * 厂商：按 name 找；不存在则插入，存在则只补空字段（base_url/timeout），不动 api_key
  * 模型：按 id 找；不存在则插入（published=True, enabled=True），存在则跳过
  这样运维在界面上改过的价格、展示名、上下架状态不会被重启冲掉。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from eap.chat.models import build_catalog
from eap.db.models import ModelEntry, ModelVendor
from eap.settings import Settings

log = logging.getLogger(__name__)


async def sync_catalog(session: AsyncSession, settings: Settings) -> dict[str, int]:
    """返回 {"vendors_added": n, "models_added": m}；失败不抛（不能拖垮启动）。"""
    try:
        vendors, specs = build_catalog(settings)
    except Exception as exc:
        log.error("模型目录配置有误，跳过同步：%s", exc)
        return {"vendors_added": 0, "models_added": 0}

    if not specs:
        log.warning("模型目录为空：请在 EAP_CHAT__MODELS 或 EAP_CHAT__MODEL_MAP 里配置可用模型")
        return {"vendors_added": 0, "models_added": 0}

    existing_vendors = {
        v.name: v for v in (await session.execute(select(ModelVendor))).scalars().all()
    }
    existing_models = set((await session.execute(select(ModelEntry.id))).scalars().all())

    v_added = m_added = 0
    id_by_name: dict[str, str] = {}
    for name, v in vendors.items():
        row = existing_vendors.get(name)
        if row is None:
            row = ModelVendor(
                id=f"mv_{name}"[:64],
                name=name,
                base_url=v.base_url,
                api_key_ct="",  # 配置里的 key 留在配置里；界面可单独录入并加密存储
                api_key_hint=(v.api_key[-4:] if v.api_key else ""),
                enabled=True,
                timeout_s=int(v.timeout_s),
                extra_headers=dict(v.extra_headers or {}),
            )
            session.add(row)
            v_added += 1
            log.info("模型厂商已入库：%s", name)
        else:
            # 只补空值，不动已有配置（可能已在界面里改过）
            if not row.base_url:
                row.base_url = v.base_url
        id_by_name[name] = row.id

    # 必须先把厂商写下去：ModelEntry 有外键指向 vendor，
    # SQLAlchemy 没有 relationship 就无法自动排出插入顺序（实测报 1452 外键失败）。
    await session.flush()

    for s in specs:
        if s.id in existing_models:
            continue
        vid = id_by_name.get(s.vendor)
        if not vid:
            log.warning("模型 %s 引用了未知厂商 %s，跳过", s.id, s.vendor)
            continue
        session.add(
            ModelEntry(
                id=s.id,
                vendor_id=vid,
                model_name=s.model,
                label=s.label or s.id,
                aliases=list(s.aliases),
                reasoning=bool(getattr(s, "reasoning", False)),
                enabled=True,
                published=True,
                sort_order=0,
            )
        )
        m_added += 1

    if v_added or m_added:
        await session.commit()
        log.info("模型目录已同步：新增厂商 %d / 新增模型 %d", v_added, m_added)
    return {"vendors_added": v_added, "models_added": m_added}


async def _main() -> int:
    """命令行入口：python -m eap.chat.catalog_sync

    为什么用 CLI 而不是 FastAPI 启动钩子：
      本项目的 app 用 lifespan 创建，Starlette 在设置 lifespan 后**不会执行**
      `router.on_startup` 里的回调——钩子写了也不会跑（我踩过）。
      放在迁移步骤里执行，顺序明确、失败可见。
    """
    from eap.db import build_engine, build_sessionmaker, session_scope
    from eap.settings import get_settings

    settings = get_settings()
    engine = build_engine(settings)
    sm = build_sessionmaker(engine)
    async with session_scope(sm) as session:
        r = await sync_catalog(session, settings)
    await engine.dispose()
    print(f"模型目录同步完成：新增厂商 {r['vendors_added']} / 新增模型 {r['models_added']}")
    return 0


if __name__ == "__main__":
    import asyncio
    import sys

    sys.exit(asyncio.run(_main()))
