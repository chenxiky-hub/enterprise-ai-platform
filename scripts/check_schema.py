"""schema 漂移自检。

背景：`create_all` 只建表不改表。模型新增字段后，老库不会自动加列，
表现为运行期 `no column named xxx`——排查成本高。本脚本在启动前把差异摊开。

用法：
    .venv/Scripts/python.exe scripts/check_schema.py
退出码：0 一致 / 1 有漂移
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import inspect

from eap.db import (
    Base,
    build_engine,
    models,  # noqa: F401  注册全部模型
)
from eap.settings import get_settings


async def main() -> int:
    settings = get_settings()
    engine = build_engine(settings)
    drift = 0
    try:
        async with engine.connect() as conn:
            actual = await conn.run_sync(lambda c: inspect(c).get_table_names())
            for table in Base.metadata.sorted_tables:
                if table.name not in actual:
                    print(f"✗ 缺表: {table.name}")
                    drift += 1
                    continue
                cols = await conn.run_sync(lambda c, t=table.name: {x["name"] for x in inspect(c).get_columns(t)})
                expected = {c.name for c in table.columns}
                missing = expected - cols
                extra = cols - expected
                if missing:
                    print(f"✗ {table.name} 缺列: {', '.join(sorted(missing))}")
                    drift += 1
                if extra:
                    print(f"· {table.name} 多出列（无害）: {', '.join(sorted(extra))}")
    finally:
        await engine.dispose()

    if drift:
        print(f"\n发现 {drift} 处漂移。开发环境可删库重建（make reset-db）；生产必须写 Alembic 迁移。")
        return 1
    # 明确表数口径：业务表 vs 框架表，避免"文档 20 / 实库 21"的误会
    biz = len(Base.metadata.sorted_tables)
    framework = len(actual) - biz
    print(f"schema 一致 ✓  业务表 {biz} 张 + 框架表 {framework} 张 = 实库共 {len(actual)} 张")
    if framework > 0:
        print(f"  （框架表：{', '.join(sorted(set(actual) - {t.name for t in Base.metadata.sorted_tables}))}）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
