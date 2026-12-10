#!/usr/bin/env python
"""孤儿数据巡检：检查"逻辑外键"有没有断。

为什么需要它：
  库里只有 15 个真外键（身份/权限/模型目录/执行树），
  审计、用量、内容、会话这些表**故意不挂外键**——审计必须比用户活得久，
  真挂了 CASCADE，删一个用户就把审计删了，那是合规灾难。
  但"故意不加"必须配一个可验证的兜底，否则约定只存在于人的记忆里。

判定口径：
  block  —— 出现孤儿即视为数据损坏（内部引用，理论上不该断）
  warn   —— 允许少量，但要看得见（历史脏数据、跨系统 ID、多态引用）

用法：
    python scripts/check_integrity.py            # 人读
    python scripts/check_integrity.py --json     # 给脚本/告警用
    python scripts/check_integrity.py --strict   # warn 也算失败（发版前用）
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


@dataclass(frozen=True)
class Relation:
    """一条逻辑外键：子表.列 → 父表.主键。"""

    child: str
    column: str
    parent: str
    parent_key: str = "id"
    mode: str = "block"  # block / warn
    why: str = ""


RELATIONS: tuple[Relation, ...] = (
    # ── 内部引用：按业务规则不该断，断了就是 bug ──
    Relation("cx_eap_sessions", "user_id", "cx_eap_users", mode="block", why="会话必须属于一个用户"),
    Relation("cx_eap_messages", "session_id", "cx_eap_sessions", mode="block", why="消息必须挂在会话下"),
    Relation("cx_eap_runs", "session_id", "cx_eap_sessions", mode="block", why="执行必须挂在会话下"),
    Relation("cx_eap_user_roles", "user_id", "cx_eap_users", mode="block", why="授权不能指向不存在的用户（越权风险）"),
    Relation("cx_eap_user_roles", "role_id", "cx_eap_roles", mode="block", why="授权不能指向不存在的角色"),
    Relation("cx_eap_model_entries", "vendor_id", "cx_eap_model_vendors", mode="block", why="模型必须属于一个厂商"),
    # ── 事实/审计类：允许历史脏数据，但要可见 ──
    Relation(
        "cx_eap_llm_usage",
        "user_id",
        "cx_eap_users",
        mode="warn",
        why="用量是历史账单：用户被清理后用量要保留",
    ),
    Relation(
        "cx_eap_llm_usage",
        "model_id",
        "cx_eap_model_entries",
        mode="warn",
        why="模型下线后历史用量必须保留（否则月度账单对不上）",
    ),
    Relation(
        "cx_eap_audit_logs",
        "run_id",
        "cx_eap_runs",
        mode="warn",
        why="审计比执行活得久：执行记录清理后审计仍应保留",
    ),
    Relation(
        "cx_eap_llm_content",
        "user_id",
        "cx_eap_users",
        mode="warn",
        why="内容留存按 90 天滚动删，用户可能先被停用",
    ),
)


def build_sql(rel: Relation) -> str:
    """一条 SQL 数孤儿：左连接找不到父行即为孤儿。"""
    return (
        f"SELECT COUNT(*) FROM `{rel.child}` c "
        f"LEFT JOIN `{rel.parent}` p ON p.`{rel.parent_key}` = c.`{rel.column}` "
        f"WHERE c.`{rel.column}` IS NOT NULL AND c.`{rel.column}` <> '' AND p.`{rel.parent_key}` IS NULL"
    )


async def check(engine: object, strict: bool = False) -> tuple[bool, list[dict]]:
    """异步引擎（项目统一用 async SQLAlchemy）。"""
    from sqlalchemy import text

    results: list[dict] = []
    ok = True
    async with engine.connect() as conn:  # type: ignore[attr-defined]
        for rel in RELATIONS:
            try:
                n = int((await conn.execute(text(build_sql(rel)))).scalar() or 0)
            except Exception as exc:  # 表不存在/权限不足时不能让整个巡检崩掉
                results.append({**rel.__dict__, "orphans": None, "error": str(exc)[:120]})
                ok = False
                continue
            results.append({**rel.__dict__, "orphans": n, "error": ""})
            if n and (rel.mode == "block" or strict):
                ok = False
    return ok, results


def main() -> int:
    ap = argparse.ArgumentParser(description="孤儿数据巡检")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="warn 级孤儿也算失败")
    a = ap.parse_args()

    import asyncio

    from eap.db import build_engine
    from eap.settings import get_settings

    engine = build_engine(get_settings())
    ok, results = asyncio.run(check(engine, strict=a.strict))

    if a.json:
        print(json.dumps({"ok": ok, "results": results}, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    print(f"{'关系':<52} {'模式':<6} {'孤儿':>6}")
    print("-" * 70)
    for r in results:
        rel = f"{r['child']}.{r['column']} → {r['parent']}.{r['parent_key']}"
        n = "ERR" if r["orphans"] is None else str(r["orphans"])
        flag = ""
        if r["orphans"] is None:
            flag = "  ⚠ 检查失败"
        elif r["orphans"] and r["mode"] == "block":
            flag = "  ❌ 数据损坏"
        elif r["orphans"]:
            flag = "  ⚠ 历史遗留（可见即可）"
        print(f"{rel:<52} {r['mode']:<6} {n:>6}{flag}")

    blocks = [r for r in results if r["orphans"] and r["mode"] == "block"]
    warns = [r for r in results if r["orphans"] and r["mode"] == "warn"]
    print()
    if blocks:
        print(f"❌ 发现 {len(blocks)} 处内部引用断裂 —— 这是数据损坏，必须修")
    elif warns:
        print(f"✅ 无内部引用断裂；{len(warns)} 处历史遗留（按 warn 口径允许）")
    else:
        print("✅ 全部关系完整，无孤儿")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
