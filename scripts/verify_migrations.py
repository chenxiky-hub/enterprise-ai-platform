"""迁移往返验证：在**临时库**上跑 upgrade → 对账 → downgrade → 再 upgrade。

为什么需要它：
    Alembic autogenerate 生成的 ``downgrade()`` 会逐条 ``drop_index``，
    而 MySQL 拒绝删除被外键依赖的索引（1553），于是"能升不能降"。
    这种问题只有真跑一遍降级才会暴露——本项目已经踩过两次。

    本脚本不碰任何业务库：默认使用 ``eap_migrate_check``，用完即删。

用法：
    python scripts/verify_migrations.py
退出码：0 通过 / 1 失败
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

SCRATCH = "eap_migrate_check"


def _run(args: list[str], env: dict[str, str]) -> tuple[int, str]:
    p = subprocess.run(
        args,
        cwd=str(Path.cwd()),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return p.returncode, (p.stdout or "") + (p.stderr or "")


async def _db(sql: str) -> list[tuple]:
    import asyncmy

    from eap.settings import get_settings

    s = get_settings()
    conn = await asyncmy.connect(
        host=s.db.host,
        port=s.db.port,
        user=s.db.user,
        password=s.db.password.get_secret_value(),
        autocommit=True,
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute("SET sql_notes=0")
            await cur.execute(sql)
            try:
                return list(await cur.fetchall())
            except Exception:
                return []
    finally:
        conn.close()


async def _tables() -> list[str]:
    rows = await _db(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        f"WHERE TABLE_SCHEMA='{SCRATCH}' AND TABLE_TYPE='BASE TABLE' "
        "AND TABLE_NAME<>'alembic_version' ORDER BY TABLE_NAME"
    )
    return [r[0] for r in rows]


async def main() -> int:
    from eap.db import (
        Base,
        models,  # noqa: F401
    )

    expected = sorted(t.name for t in Base.metadata.sorted_tables)
    py = sys.executable
    env = {**os.environ, "EAP_DB__NAME": SCRATCH, "PYTHONPATH": "src"}

    print(f"临时库: {SCRATCH}（用完删除，不碰业务库）")
    await _db(f"DROP DATABASE IF EXISTS `{SCRATCH}`")
    await _db(f"CREATE DATABASE `{SCRATCH}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")

    problems: list[str] = []
    try:
        # 1) 空库 → head
        code, out = _run([py, "-m", "alembic", "upgrade", "head"], env)
        print(f"1) upgrade head: {'OK' if code == 0 else '失败'}")
        if code != 0:
            problems.append(f"upgrade 失败: {out[-400:]}")

        got = await _tables()
        if got != expected:
            extra, missing = sorted(set(got) - set(expected)), sorted(set(expected) - set(got))
            problems.append(f"表集合不一致：多 {extra} 缺 {missing}")
        else:
            print(f"   表集合一致（{len(got)} 张）")

        # 2) 与模型对账
        code, out = _run([py, "scripts/check_schema.py"], env)
        print(f"2) 结构对账: {'OK' if code == 0 else '失败'}")
        if code != 0:
            problems.append(f"结构与模型不一致: {out[-300:]}")

        # 3) alembic check（迁移与模型零差异）
        code, out = _run([py, "-m", "alembic", "check"], env)
        print(f"3) alembic check: {'OK' if code == 0 else '失败'}")
        if code != 0:
            problems.append(f"迁移与模型有差异: {out[-300:]}")

        # 4) 降级到 base —— 这一步最容易暴露 1553
        code, out = _run([py, "-m", "alembic", "downgrade", "base"], env)
        print(f"4) downgrade base: {'OK' if code == 0 else '失败'}")
        if code != 0:
            problems.append(f"downgrade 失败（常见原因：1553 外键依赖索引）: {out[-400:]}")
        else:
            left = await _tables()
            if left:
                problems.append(f"降级后仍有表残留: {left}")
            else:
                print("   表已清空")

        # 5) 再升一次，确认可重复
        code, out = _run([py, "-m", "alembic", "upgrade", "head"], env)
        print(f"5) 再 upgrade head: {'OK' if code == 0 else '失败'}")
        if code != 0:
            problems.append(f"二次 upgrade 失败: {out[-400:]}")
    finally:
        await _db(f"DROP DATABASE IF EXISTS `{SCRATCH}`")

    if problems:
        print(f"\n✗ 发现 {len(problems)} 处问题：")
        for p in problems:
            print("  -", p)
        return 1
    print("\n✓ 迁移往返验证通过（upgrade → 对账 → downgrade → upgrade）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
