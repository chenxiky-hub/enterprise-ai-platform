"""启动期 schema 校验的行为约束。

背景故障：权限码由 alembic 迁移写进库。若"先重启服务、后跑迁移"，
代码查不到 `admin:org:read`，界面表现为"菜单在、按钮消失"且**不报错**。
schema_guard 就是为了把这种静默错误变成启动期的显式失败。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from eap.db.schema_guard import (
    check_schema,
    expected_heads,
    startup_check,
)


def _engine():
    # 表要在同一连接里可见，内存库必须用 StaticPool
    return create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)


async def _stamp(engine, revision: str | None) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
        if revision is not None:
            await conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": revision})


def test_head_resolves_from_migration_dir() -> None:
    """head 必须能从仓库的 alembic 目录解析出来，且是真实存在于历史里的版本。"""
    heads = expected_heads()
    assert heads, "解析不到 alembic head：迁移目录缺失或 alembic.ini 的 script_location 不对"
    assert set(heads) <= _history(), f"head {heads} 不在迁移历史里"


def _history() -> set[str]:
    from eap.db.schema_guard import _known_revisions

    return set(_known_revisions())


def _a_revision_behind_head() -> str:
    head = expected_heads()[0]
    others = sorted(_history() - {head})
    assert others, "迁移历史只有一个版本，无法构造'落后'场景"
    return others[0]


async def test_ok_when_db_matches_head() -> None:
    engine = _engine()
    await _stamp(engine, expected_heads()[0])
    status = await check_schema(engine)
    assert status.ok and status.state == "ok"
    await engine.dispose()


async def test_behind_is_flagged() -> None:
    engine = _engine()
    await _stamp(engine, _a_revision_behind_head())
    status = await check_schema(engine)
    assert not status.ok
    assert status.state == "behind"
    assert "upgrade" in status.detail or "落后" in status.detail
    await engine.dispose()


async def test_unknown_revision_counts_as_ahead() -> None:
    """库里的版本在代码历史里查不到：多半是回滚了代码没回滚库。"""
    engine = _engine()
    await _stamp(engine, "deadbeef1234")
    status = await check_schema(engine)
    assert not status.ok and status.state == "ahead"
    await engine.dispose()


async def test_missing_version_table() -> None:
    """本地 create_all 的库没有 alembic_version：可解释状态，按开关放行。"""
    engine = _engine()
    strict = await check_schema(engine)
    assert strict.state == "uninitialized" and not strict.ok

    lenient = await check_schema(engine, allow_uninitialized=True)
    assert lenient.state == "uninitialized" and lenient.ok
    await engine.dispose()


async def test_strict_mode_refuses_to_start() -> None:
    engine = _engine()
    await _stamp(engine, _a_revision_behind_head())
    with pytest.raises(RuntimeError, match="alembic upgrade head"):
        await startup_check(engine, mode="strict")
    # warn 模式只告警，不阻断
    status = await startup_check(engine, mode="warn")
    assert status.state == "behind"
    await engine.dispose()


async def test_off_mode_skips_db_read() -> None:
    """off 连库都不该碰：给"库故意由外部管理"的场景留后门。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    # 不建表也不连库；若真去查会因缺表得到 uninitialized
    status = await startup_check(engine, mode="off")
    assert status.ok and status.detail == "校验已关闭"
