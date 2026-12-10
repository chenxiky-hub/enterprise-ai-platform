"""Alembic 环境配置。

要点：
1. **数据库地址只从 eap.settings 读**，不在 alembic.ini 里重复配置（避免两套漂移）。
2. 用异步引擎（应用侧是 asyncmy），所以迁移也走 async。
3. ``compare_type`` / ``compare_server_default`` 打开，否则改字段类型/默认值时
   autogenerate 会"看不见"，生成空迁移。
4. 已知限制：**注释变更不会被 autogenerate 捕获**。改表/字段注释后需要手写
   ``op.alter_column(..., comment=...)``。为此 ``make verify-sql`` 会单独比对注释。
"""

from __future__ import annotations

import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

from eap.db import (
    Base,
    models,  # noqa: F401  注册全部模型，autogenerate 依赖它
)
from eap.settings import get_settings

config = context.config
target_metadata = Base.metadata


def _norm_default(value: object) -> str | None:
    """把两边（模型侧 / 数据库反射侧）的默认值归一化，避免 MySQL 假阳性。

    踩过的坑：模型写 ``server_default=""``，MySQL 反射回来是 ``''``；
    ``false()`` 反射成 ``0``；``func.now()`` 反射成 ``CURRENT_TIMESTAMP``。
    形态不同 → Alembic 判定"有变更"，于是每次 ``alembic check`` 都报 20 处假差异，
    久了就没人看这个检查了。这里统一成可比较的语义值。
    """
    if value is None:
        return None
    s = str(value).strip().strip("'\"()").strip().lower()
    if s in {"0", "false"}:
        return "false"
    if s in {"1", "true"}:
        return "true"
    if s in {"now()", "current_timestamp", "current_timestamp()"}:
        return "now"  # 同一语义的时间默认值，不因写法不同判为变更
    return s


def _compare_server_default(
    context, inspected_column, metadata_column, inspected_default, metadata_default, *args, **kw
) -> bool:
    return _norm_default(inspected_default) == _norm_default(metadata_default)


def _url() -> str:
    # alembic 的 ini 配置会对 % 做插值，口令里含 % 时必须转义
    return get_settings().db.dsn().replace("%", "%%")


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        compare_server_default=_compare_server_default,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=_compare_server_default,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    config.set_main_option("sqlalchemy.url", _url())
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
