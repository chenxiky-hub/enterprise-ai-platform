#!/usr/bin/env python
"""清理过期的模型输入输出内容。

用法：
    ./.venv/Scripts/python.exe scripts/purge_content.py            # 按配置保留期（默认 90 天）
    ./.venv/Scripts/python.exe scripts/purge_content.py --days 30  # 临时覆盖
    ./.venv/Scripts/python.exe scripts/purge_content.py --dry-run  # 只看会删多少

建议挂定时任务（Windows 任务计划 / Linux cron），每天凌晨跑一次：
    0 3 * * *  cd /path/to/repo && ./.venv/Scripts/python.exe scripts/purge_content.py

为什么单独一个脚本而不是塞进 API：
  清理是运维动作，不该依赖"有没有人打开界面"；但接口方式也保留了
  （POST /v1/admin/content/purge），方便在界面上手动触发。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from eap.db import build_engine, build_sessionmaker, session_scope
from eap.db.models import LlmContent
from eap.observability.content import purge
from eap.settings import get_settings


async def main(days: int | None, dry_run: bool) -> int:
    settings = get_settings()
    keep = days if days is not None else settings.content.keep_days
    engine = build_engine(settings)
    sm = build_sessionmaker(engine)

    async with session_scope(sm) as session:
        total = (await session.execute(select(func.count()).select_from(LlmContent))).scalar() or 0
        print(f"内容总数: {total}")

        if keep <= 0:
            print("保留期为 0，跳过（不删任何内容）")
            return 0

        cutoff = datetime.now(UTC) - timedelta(days=keep)
        old = (
            await session.execute(
                select(
                    func.count().label("rows"),
                    func.coalesce(func.sum(LlmContent.chars), 0).label("chars"),
                ).where(LlmContent.created_at < cutoff)
            )
        ).first()
        old_rows = int(old.rows or 0) if old else 0
        old_chars = int(old.chars or 0) if old else 0
        print(f"早于 {cutoff.date()}（保留 {keep} 天）的内容: {old_rows} 条 / {old_chars} 字")

        if dry_run:
            print("dry-run：不删除")
            return old_rows

        n = await purge(session, keep_days=keep)
        print(f"已删除 {n} 条")

    await engine.dispose()
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=None, help="保留天数（默认取配置）")
    ap.add_argument("--dry-run", action="store_true", help="只统计不删除")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.days, a.dry_run)))
