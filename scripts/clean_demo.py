#!/usr/bin/env python
"""删除演示账号及其演示数据（企业正式启用前跑一次）。

为什么保留演示账号、只提供删除脚本：
  演示账号是"新人第一眼能看懂这东西能干什么"的最短路径。
  `bootstrap.py` 建库时把它们带上，企业试用完再删——比"装完空空如也"友好得多。

删除范围（**审计日志永不删**，这是原则）：
  users        planner / supplier_demo / nobody_demo / nb_supplier / pwd_test_*
  sessions     这些用户名下的会话（级联删 messages）
  runs         这些用户名下的 Agent 运行（级联删 run_steps）
  usage        这些用户的用量记录（可选，用 --purge-usage）
  content      这些用户的模型输入输出（可选，同上）
  api_keys     这些用户的虚拟 Key
  user_roles   关联角色绑定

保留：
  admin（超管，企业改口令后继续用）
  audit_logs（审计留痕，删了就失去审计意义）

用法：
    python scripts/clean_demo.py              # 只报告，不删
    python scripts/clean_demo.py --yes        # 执行删除
    python scripts/clean_demo.py --yes --purge-usage   # 连用量/内容一起删
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import delete, func, select

from eap.db import build_engine, build_sessionmaker, session_scope
from eap.db.models import (
    ApiKey,
    LlmContent,
    LlmUsage,
    Message,
    Run,
    RunStep,
    Session,
    User,
    UserRole,
)
from eap.settings import get_settings

DEMO_USERNAMES = ("planner", "supplier_demo", "nobody_demo", "nb_supplier")
DEMO_PREFIXES = ("pwd_test_", "demo_")


def is_demo(username: str) -> bool:
    u = (username or "").lower()
    return u in DEMO_USERNAMES or any(u.startswith(p) for p in DEMO_PREFIXES)


async def main(apply: bool, purge_usage: bool) -> int:
    settings = get_settings()
    engine = build_engine(settings)
    sm = build_sessionmaker(engine)

    async with session_scope(sm) as s:
        users = (await s.execute(select(User))).scalars().all()
        demo = [u for u in users if is_demo(u.username)]
        keep = [u for u in users if not is_demo(u.username)]

        if not demo:
            print("没有演示账号（可能已经删过了）")
            await engine.dispose()
            return 0

        ids = [u.id for u in demo]
        print(f"将删除 {len(demo)} 个演示账号：")
        for u in demo:
            print(f"  - {u.username:16} {u.display_name or ''}")
        print(f"保留 {len(keep)} 个账号：{', '.join(u.username for u in keep) or '（无）'}")

        # 统计影响面（让用户在按 --yes 之前看到会丢多少）
        async def count(model, cond):
            return (await s.execute(select(func.count()).select_from(model).where(cond))).scalar() or 0

        n_sess = await count(Session, Session.user_id.in_(ids))
        n_run = await count(Run, Run.user_id.in_(ids))
        # messages 没有 user_id：按会话归属统计（这才是级联删除的真实范围）
        demo_sessions = (await s.execute(select(Session.id).where(Session.user_id.in_(ids)))).scalars().all()
        n_msg = await count(Message, Message.session_id.in_(demo_sessions)) if demo_sessions else 0
        n_use = await count(LlmUsage, LlmUsage.user_id.in_(ids))
        n_key = await count(ApiKey, ApiKey.user_id.in_(ids))

        print("\n将级联清理：")
        print(f"  会话 {n_sess} / 消息 {n_msg} / Agent 运行 {n_run} / 虚拟 Key {n_key}")
        if purge_usage:
            print(f"  用量记录 {n_use}（--purge-usage 已开启）")
        else:
            print(f"  用量记录 {n_use}（保留：成本报表仍需要历史）")
        print("  审计日志：**不删**（删了就失去审计意义）")

        if not apply:
            print("\n这只是预演。确认无误后加 --yes 执行。")
            await engine.dispose()
            return 0

        # 顺序很重要：先子表后主表，否则外键报错
        if purge_usage:
            await s.execute(delete(LlmContent).where(LlmContent.user_id.in_(ids)))
            await s.execute(delete(LlmUsage).where(LlmUsage.user_id.in_(ids)))

        runs = (await s.execute(select(Run.id).where(Run.user_id.in_(ids)))).scalars().all()
        if runs:
            await s.execute(delete(RunStep).where(RunStep.run_id.in_(runs)))
        await s.execute(delete(Run).where(Run.user_id.in_(ids)))

        sessions = (await s.execute(select(Session.id).where(Session.user_id.in_(ids)))).scalars().all()
        if sessions:
            await s.execute(delete(Message).where(Message.session_id.in_(sessions)))
        await s.execute(delete(Session).where(Session.user_id.in_(ids)))

        await s.execute(delete(ApiKey).where(ApiKey.user_id.in_(ids)))
        await s.execute(delete(UserRole).where(UserRole.user_id.in_(ids)))
        await s.execute(delete(User).where(User.id.in_(ids)))

        print(f"\n已删除 {len(demo)} 个演示账号及其数据")

    await engine.dispose()
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="删除演示账号与演示数据")
    ap.add_argument("--yes", action="store_true", help="真正执行（默认只预演）")
    ap.add_argument("--purge-usage", action="store_true", help="连用量与内容一起删")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.yes, a.purge_usage)))
