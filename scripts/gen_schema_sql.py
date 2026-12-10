"""从 SQLAlchemy 模型生成 MySQL DDL 文档。

产物：``docs/sql/schema.sql``（含表注释、字段注释、索引、外键、CHECK 约束）。

为什么生成而不是手写：
    手写 DDL 必然与模型漂移。这里以 models.py 为唯一事实来源，
    ``make schema-sql`` 重新生成，``make check-sql`` 在 CI 里比对是否过期。

用法：
    python scripts/gen_schema_sql.py            # 生成/覆盖 docs/sql/schema.sql
    python scripts/gen_schema_sql.py --check    # 只校验是否与模型一致（过期则退出码 1）
"""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from eap.db import (
    Base,
    models,  # noqa: F401  注册全部模型
)

OUT = Path("docs/sql/schema.sql")
DB_NAME = "eap"

HEADER = f"""-- ============================================================================
-- 企业 AI 平台 · 数据库结构（MySQL 8.0）
--
-- 本文件由 `make schema-sql` 自动生成，**请勿手工修改**。
-- 唯一事实来源：src/eap/db/models.py
-- 修改流程：改 models.py → make schema-sql → 提交本文件
-- 一致性校验：make check-sql（CI 用，过期则失败）
--
-- **命名规范**：所有业务表统一 `cx_eap_` 前缀，索引统一 `ix_cx_eap_` 前缀。
--   例：表 `cx_eap_users`、索引 `ix_cx_eap_runs_user_started`。
--   唯一例外是框架表 `alembic_version`（Alembic 自身约定，不参与改名）。
--
-- **表数口径**（避免"文档 20 / 实库 21"这类误会）：
--   本文件只列**业务表** {{biz_count}} 张。
--   实库里还会多一张框架表 `alembic_version`（Alembic 记录迁移版本用，不是业务模型），
--   所以 information_schema 里看到的是 {{biz_count}} + 1 = {{total_count}} 张。
--   核对命令：python scripts/check_schema.py
--
-- 说明：
--   * 字符集统一 utf8mb4 / utf8mb4_0900_ai_ci（支持 emoji 与大小写不敏感比对）
--   * 时间字段统一存 UTC（连接级 SET time_zone='+00:00'）
--   * 所有 NOT NULL 列都带 DEFAULT，保证 DBA 手工插数不会因缺列报 1364
--   * TEXT 列使用表达式默认值 DEFAULT ('')（MySQL 不允许 TEXT 字面量默认值）
--   * 生产环境建表后应立即收回 audit_logs 的 UPDATE/DELETE 权限（append-only）
-- ============================================================================

SET NAMES utf8mb4;
SET time_zone = '+00:00';

CREATE DATABASE IF NOT EXISTS `{DB_NAME}`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE `{DB_NAME}`;

"""

FOOTER = """
-- ============================================================================
-- 索引一览（按表）
-- ============================================================================
"""


def _inline_indexes(ddl: str, table) -> str:
    """把 Index 内联进 CREATE TABLE。

    SQLAlchemy 的 MySQL 方言在这里不会自动渲染 ``Index(...)`` 声明的索引，
    若只依赖 CreateTable，产物会是一张**没有二级索引**的表——DBA 照着执行就出事。
    因此这里手工拼 KEY 子句，保证单条 CREATE TABLE 就是完整结构。
    """
    idx_lines: list[str] = []
    for idx in sorted(table.indexes, key=lambda i: i.name or ""):
        cols = ", ".join(f"`{c.name}`" for c in idx.columns)
        kind = "UNIQUE KEY" if idx.unique else "KEY"
        idx_lines.append(f"\t{kind} `{idx.name}` ({cols})")

    if not idx_lines:
        return ddl

    pos = ddl.rfind("\n)")
    if pos < 0:
        return ddl
    return ddl[:pos] + ",\n" + ",\n".join(idx_lines) + ddl[pos:]


def render() -> str:
    dialect = mysql.dialect()
    biz = len(Base.metadata.sorted_tables)
    header = HEADER.replace("{biz_count}", str(biz)).replace("{total_count}", str(biz + 1))
    chunks: list[str] = [header]
    index_lines: list[str] = []

    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=dialect)).strip()
        if ddl.startswith("CREATE TABLE "):
            ddl = ddl.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
        ddl = _inline_indexes(ddl, table)
        ddl = ddl.replace(")COMMENT=", ") COMMENT=")

        chunks.append("-- ---------------------------------------------------------------------------\n")
        chunks.append(f"-- {table.name}：{table.comment or '（缺表注释）'}\n")
        chunks.append("-- ---------------------------------------------------------------------------\n")
        chunks.append(ddl + ";\n\n")

        for idx in sorted(table.indexes, key=lambda i: i.name or ""):
            cols = ", ".join(f"`{c.name}`" for c in idx.columns)
            kind = "UNIQUE KEY" if idx.unique else "KEY"
            index_lines.append(f"--   {table.name:18} {kind:10} {idx.name:34} ({cols})")
        for con in table.constraints:
            if con.__class__.__name__ == "UniqueConstraint" and con.name:
                cols = ", ".join(f"`{c.name}`" for c in con.columns)
                index_lines.append(f"--   {table.name:18} {'UNIQUE KEY':10} {con.name:34} ({cols})")

    chunks.append(FOOTER)
    chunks.extend(line + "\n" for line in index_lines)
    chunks.append(f"\n-- 共 {len(Base.metadata.sorted_tables)} 张业务表\n")

    # 框架表：由 Alembic 自建，不在 models.py 里，所以单独列一段，
    # 否则看文档的人会问"实库 21 张，文档怎么只有 20 张"。
    appendix = f"""
-- ============================================================================
-- 附录：框架表（不由 models.py 生成，不在上面的业务表之内）
-- ============================================================================
--
-- alembic_version —— 迁移版本记账表
--   * 谁建的：Alembic 自己（建表语句里没有 comment 参数，所以原样为空，
--     由迁移 6aa5a53fd4f9 补上注释）
--   * 干什么：记录已应用的迁移版本，每行一个版本号；最新一条 = 当前 head
--   * 查看：`alembic current`
--   * 不要手工删改：删掉后 upgrade 会从头重放，创建已存在的表会失败
--
CREATE TABLE IF NOT EXISTS `alembic_version` (
  `version_num` varchar(32) NOT NULL,
  PRIMARY KEY (`version_num`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='Alembic 迁移版本记账表（框架表，非业务）：每行一个已应用的迁移版本号，最新版本 = 当前 head';

-- 业务表 {biz} 张 + 框架表 1 张 = 实库共 {biz + 1} 张
"""
    chunks.append(appendix)
    return "".join(chunks)


def main() -> int:
    sql = render()
    check = "--check" in sys.argv

    if check:
        if not OUT.exists():
            print(f"✗ 缺少 {OUT}，请执行 make schema-sql")
            return 1
        current = OUT.read_text(encoding="utf-8")
        if current != sql:
            print(f"✗ {OUT} 与模型不一致（模型已改但未重新生成）")
            print("  修复：make schema-sql")
            return 1
        print(f"✓ {OUT} 与模型一致")
        return 0

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(sql, encoding="utf-8", newline="\n")
    tables = len(Base.metadata.sorted_tables)
    cols = sum(len(t.columns) for t in Base.metadata.sorted_tables)
    print(f"✓ 已生成 {OUT}：{tables} 张表 / {cols} 个字段")
    return 0


if __name__ == "__main__":
    sys.exit(main())
