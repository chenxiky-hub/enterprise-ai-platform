"""开发环境重置：删表 → 按模型重建 → seed。**仅非生产**。

为什么需要它：
- 开发期没有 Alembic 时，模型改动无法增量迁移；
- `create_all` 只建表不改表，漂移靠 `check_schema.py` 发现，靠本脚本消除。

生产环境必须用 Alembic，本脚本会在 staging/prod 直接拒绝执行。
"""

from __future__ import annotations

import asyncio
import pathlib
import sys

from eap.db import Base, build_engine, build_sessionmaker, session_scope
from eap.db.seed import seed
from eap.settings import get_settings


async def main() -> int:
    s = get_settings()
    if s.environment not in ("local", "dev", "test"):
        print(f"✗ 当前 environment={s.environment}，禁止重置库。生产请用 Alembic。")
        return 2

    print(f"目标库: {s.db.safe_repr()}")
    engine = build_engine(s)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        sm = build_sessionmaker(engine)
        async with session_scope(sm) as session:
            await seed(session)
    finally:
        await engine.dispose()

    if s.db.dialect == "sqlite":
        for f in pathlib.Path("data").glob("*.db-*"):
            f.unlink(missing_ok=True)
    print("✓ 重置完成")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
