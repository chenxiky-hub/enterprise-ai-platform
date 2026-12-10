"""数据库基础设施。

- SQLAlchemy 2.0 异步 + 显式事务边界（session_scope）
- 本地/测试默认 SQLite(aiosqlite)；开发与生产主库为 MySQL(asyncmy)
- schema 变更一律走 Alembic（见 alembic/），代码里不建表
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from eap.settings import Settings

log = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


def build_engine(settings: Settings) -> AsyncEngine:
    url = settings.db.dsn()
    kwargs: dict = {"echo": settings.db.echo, "future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in url:
            from sqlalchemy.pool import StaticPool

            kwargs["poolclass"] = StaticPool
    else:
        kwargs.update(
            pool_size=settings.db.pool_size,
            max_overflow=settings.db.max_overflow,
            pool_pre_ping=True,  # MySQL wait_timeout 掐连接后，靠探活重建而不是抛错
            pool_recycle=1800,
        )
        if url.startswith("mysql"):
            # MySQL 的语句超时单位是毫秒；-c options 是 PostgreSQL 语法，混用会连不上
            # 时区必须锁 UTC：MySQL 的 NOW() 返回服务器本地时间（本机是 CST），
            # 而应用侧写的是 UTC，混用会让同一行的 created_at / updated_at 差 8 小时。
            kwargs["connect_args"] = {
                "init_command": (
                    f"SET time_zone='+00:00', SESSION max_execution_time={settings.db.statement_timeout_ms}"
                )
            }
        else:
            kwargs["connect_args"] = {"options": f"-c statement_timeout={settings.db.statement_timeout_ms}"}
    engine = create_async_engine(url, **kwargs)

    if url.startswith("sqlite"):
        # SQLite 默认**不**强制外键，级联删除/约束检查都会静默失效，
        # 造成"SQLite 测试通过、MySQL 线上报错"。这里显式打开，让两边语义一致。
        from sqlalchemy import event

        @event.listens_for(engine.sync_engine, "connect")
        def _sqlite_fk_on(dbapi_connection, _record):  # pragma: no cover - 连接级钩子
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def ensure_utc(value: datetime | None) -> datetime | None:
    """MySQL 的 DATETIME 不带时区，读出来是 naive；统一按 UTC 解释。

    不这么做就会出现 ``can't compare offset-naive and offset-aware datetimes``
    —— 这类错误只在真实数据库上出现，SQLite 测试里发现不了。
    """
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def build_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


@asynccontextmanager
async def session_scope(sm: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """一个业务动作一个事务；异常回滚，正常提交。"""
    async with sm() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：请求级会话，异常回滚。"""
    sm: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with session_scope(sm) as session:
        yield session
