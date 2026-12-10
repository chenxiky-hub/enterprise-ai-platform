"""确保目标库存在（MySQL）。幂等，可重复执行。

用途：新同学 onboarding / CI 初始化时，不必手动执行 CREATE DATABASE。
只建库，不建表——建表仍由 auto_create(非生产) 或 Alembic(生产) 负责。
"""

from __future__ import annotations

import asyncio
import re
import sys

from eap.settings import get_settings

SAFE_NAME = re.compile(r"^[A-Za-z0-9_]{1,64}$")


async def main() -> int:
    s = get_settings()
    if s.db.dialect != "mysql":
        print(f"当前 dialect={s.db.dialect}，无需建库")
        return 0

    if not SAFE_NAME.match(s.db.name):
        print(f"✗ 库名不合法: {s.db.name!r}")
        return 2

    import asyncmy

    conn = await asyncmy.connect(
        host=s.db.host,
        port=s.db.port,
        user=s.db.user,
        password=s.db.password.get_secret_value(),
        connect_timeout=8,
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{s.db.name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
            await cur.execute(f"SHOW CREATE DATABASE `{s.db.name}`")
            row = await cur.fetchone()
            print(f"✓ 库就绪: {s.db.name}")
            print(f"  {row[1]}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
