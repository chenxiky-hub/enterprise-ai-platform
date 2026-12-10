# 数据库结构文档

本目录存放**可直接执行**的 MySQL 建库脚本，供 DBA 审阅、环境初始化、问题排查使用。

| 文件 | 说明 |
|---|---|
| `schema.sql` | 全量结构（11 张表），含表注释、字段注释、索引、外键、CHECK 约束 |

## 重要：不要手改 schema.sql

`schema.sql` 由脚本从模型生成，**唯一事实来源是 `src/eap/db/models.py`**。
手改会在下次生成时被覆盖，而且会和模型漂移。

```
改 models.py → make schema-sql → 提交 schema.sql
```

## 命令

```bash
make schema-sql    # 从模型重新生成 docs/sql/schema.sql
make check-sql     # 校验 schema.sql 是否与模型一致（CI 用，过期则失败）
make verify-sql    # 在临时库 eap_ddl_check 真执行一遍，并逐字段对账
```

`make verify-sql` 是这三个里最硬的：它会真的建库建表，比对
表名、字段名、**表注释、字段注释、索引数量**，然后删掉临时库。
只靠肉眼看 SQL 不算验证。

## 怎么执行

命令行（推荐，脚本本身带 `CREATE DATABASE IF NOT EXISTS`）：

```bash
mysql -h 127.0.0.1 -P 3306 -u root -p < docs/sql/schema.sql
```

DataGrip / Navicat：打开文件 → 选中全部 → 执行。文件已含 `USE eap;`，无需手动选库。

PowerShell 下如果中文乱码，先执行 `chcp 65001`，或改用：

```powershell
Get-Content docs/sql/schema.sql -Encoding UTF8 | mysql -h 127.0.0.1 -P 3306 -u root -p
```

## 已有数据的环境

`schema.sql` 用的是 `CREATE TABLE IF NOT EXISTS`，**不会**改已存在的表。
已有数据的库要加字段/改注释，必须走 `ALTER TABLE`（或后续的 Alembic 迁移），
不要在业务库上重跑这个文件来"修结构"。

## 与 Alembic 的关系

两者并存，职责不同，**不要混用**：

| | `schema.sql` | Alembic（`alembic/versions/`） |
|---|---|---|
| 面向 | 从零建库、审阅、交付 DBA | 已有库的增量演进 |
| 用法 | `mysql < docs/sql/schema.sql` | `make migrate` |
| 权威性 | 由模型**生成**的快照 | 变更历史的**唯一**依据 |

规则：

- **生产只允许 Alembic**。`db.auto_create` 在生产被 config validator 强制关闭。
- 新环境：`make init-db`（建库+seed）或直接执行 `schema.sql`。
- 存量环境加字段：`make migrate-new m="..."` → 审阅生成的脚本 → `make migrate`。
- 任何时候 `make migrate-check` 应输出 `No new upgrade operations detected`。

已知限制：**注释变更不会被 autogenerate 捕获**（改表/字段注释要手写 `op.alter_column(..., comment=...)`），
所以注释仍以 `schema.sql` 的比对结果为准。

## 变更检查清单

改表结构时逐条确认：

- [ ] 新表有表注释 `comment=`？新字段有字段注释？
- [ ] 新的 `NOT NULL` 列有 `server_default`？（否则 MySQL 严格模式 1364）
- [ ] `TEXT` 列的默认值用了表达式 `DEFAULT ('')`？（字面量会被 1101 拒绝）
- [ ] 时间字段是 `DateTime(timezone=True)` 且由应用写 UTC？
- [ ] 高频查询条件加了索引？索引名遵循 `ix_<表>_<列>`？
- [ ] 跑了 `make schema-sql && make check-sql && make verify-sql`？
- [ ] 在对应设计文档记录结构变更？
