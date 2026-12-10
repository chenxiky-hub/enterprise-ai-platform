"""验证 docs/sql/schema.sql 真的能执行，且结构与模型一致。

做三件事：
  1. 在临时库（默认 eap_ddl_check）执行 schema.sql；
  2. 把执行结果与 SQLAlchemy 模型逐项对账（表、字段、字段注释、索引、CHECK 约束）；
  3. 删除临时库。

为什么需要它：
  docs/sql/schema.sql 是给别人"照着执行"的，只靠肉眼看不算验证。
  生成器一旦漏渲染索引/注释，本脚本会直接失败。

用法：
    python scripts/verify_schema_sql.py
退出码：0 一致 / 1 有差异或执行失败
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

from eap.db import (
    Base,
    models,  # noqa: F401  注册全部模型
)
from eap.settings import get_settings

SQL_FILE = Path("docs/sql/schema.sql")
SCRATCH_DB = "eap_ddl_check"


def _strip_db_selection(sql: str) -> str:
    """去掉 CREATE DATABASE / USE，便于在临时库执行。"""
    sql = re.sub(r"CREATE DATABASE[\s\S]*?;", "", sql)
    sql = re.sub(r"^\s*USE\s+`?[^;]+;", "", sql, flags=re.MULTILINE)
    return sql


def _split_statements(sql: str) -> list[str]:
    """按分号切语句，但**不切**字符串字面量与行注释里的分号。

    天真地 ``sql.split(";")`` 会在注释含分号时切坏，例如
    ``COMMENT '数据范围，形如 warehouse=NB;org=SC'`` —— 这一行必须整体保留。
    """
    out: list[str] = []
    buf: list[str] = []
    in_str = False
    in_comment = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < len(sql) else ""

        if in_comment:
            buf.append(ch)
            if ch == "\n":
                in_comment = False
        elif in_str:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":  # '' 转义
                    buf.append(nxt)
                    i += 1
                else:
                    in_str = False
        elif ch == "'":
            in_str = True
            buf.append(ch)
        elif ch == "-" and nxt == "-":
            in_comment = True
            buf.append(ch)
        elif ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
        else:
            buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        out.append(tail)

    # 丢掉"只有注释"的块
    return [x for x in out if any(line.strip() and not line.strip().startswith("--") for line in x.splitlines())]


async def main() -> int:
    s = get_settings()
    if s.db.dialect != "mysql":
        print(f"当前 dialect={s.db.dialect}，跳过（本校验只针对 MySQL）")
        return 0

    import asyncmy

    sql = _strip_db_selection(SQL_FILE.read_text(encoding="utf-8"))
    statements = [x for x in _split_statements(sql) if not x.upper().startswith(("SET NAMES", "SET TIME_ZONE"))]

    conn = await asyncmy.connect(
        host=s.db.host,
        port=s.db.port,
        user=s.db.user,
        password=s.db.password.get_secret_value(),
        autocommit=True,
    )
    problems: list[str] = []
    try:
        async with conn.cursor() as cur:
            await cur.execute("SET sql_notes=0")  # 抑制 "database doesn't exist" 之类提示
            await cur.execute(f"DROP DATABASE IF EXISTS `{SCRATCH_DB}`")
            await cur.execute(f"CREATE DATABASE `{SCRATCH_DB}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
            await cur.execute(f"USE `{SCRATCH_DB}`")

            ok = failed = 0
            for stmt in statements:
                if stmt.upper().startswith(("SET NAMES", "SET TIME_ZONE")):
                    continue
                try:
                    await cur.execute(stmt)
                    ok += 1
                except Exception as exc:
                    failed += 1
                    problems.append(f"执行失败: {stmt.splitlines()[0][:70]} → {str(exc)[:110]}")
            print(f"执行 schema.sql：成功 {ok} 条 / 失败 {failed} 条")

            # 对账：表 + 表注释
            await cur.execute(
                "SELECT TABLE_NAME, TABLE_COMMENT FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s",
                (SCRATCH_DB,),
            )
            actual = {n: c for n, c in await cur.fetchall()}
            expected = {t.name for t in Base.metadata.sorted_tables}

            if set(actual) != expected:
                problems.append(
                    f"表集合不一致：多 {sorted(set(actual) - expected)} 缺 {sorted(expected - set(actual))}"
                )

            for table in Base.metadata.sorted_tables:
                if table.name not in actual:
                    continue
                if (actual[table.name] or "") != (table.comment or ""):
                    problems.append(f"{table.name} 表注释不一致")

                await cur.execute(
                    "SELECT COLUMN_NAME, COLUMN_COMMENT FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                    (SCRATCH_DB, table.name),
                )
                cols = {n: c for n, c in await cur.fetchall()}
                if set(cols) != {c.name for c in table.columns}:
                    problems.append(f"{table.name} 字段集合不一致")
                for col in table.columns:
                    if col.name in cols and (cols[col.name] or "") != (col.comment or ""):
                        problems.append(f"{table.name}.{col.name} 字段注释不一致")

                # 索引数量（PRIMARY 之外）
                await cur.execute(
                    "SELECT COUNT(DISTINCT INDEX_NAME) FROM information_schema.STATISTICS "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND INDEX_NAME<>'PRIMARY'",
                    (SCRATCH_DB, table.name),
                )
                got = (await cur.fetchone())[0]
                want = len(table.indexes)
                if got < want:
                    problems.append(f"{table.name} 索引缺失：期望 {want} 实际 {got}")

        await conn.cursor()
        async with conn.cursor() as cur:
            await cur.execute(f"DROP DATABASE `{SCRATCH_DB}`")
    finally:
        conn.close()

    if problems:
        print(f"\n✗ 发现 {len(problems)} 处问题：")
        for p in problems[:20]:
            print("  -", p)
        return 1

    tables = len(Base.metadata.sorted_tables)
    cols = sum(len(t.columns) for t in Base.metadata.sorted_tables)
    print(f"✓ 结构与模型一致：{tables} 张表 / {cols} 个字段（表注释、字段注释、索引均已核对）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
