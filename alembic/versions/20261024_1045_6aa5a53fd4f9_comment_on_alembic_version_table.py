"""给 alembic_version 加表注释（它由 Alembic 自建，默认没有注释）

为什么需要这条迁移：
  alembic_version 不是业务模型，是 Alembic 的"迁移进度记账本"，
  建表语句由 alembic/runtime/migration.py 自己发出，且**没有 comment 参数**。
  结果是 information_schema 里这张表注释为空，看库的人不知道它是干什么的。

  这里用 ALTER TABLE 补上注释。Alembic 只在表不存在时创建它，
  已存在的表不会被重建，所以注释一旦加上就会保留。

  （表名不加 cx_eap_ 前缀：它由 Alembic 配置决定，改名需要改 env.py 的
   version_table，且在迁移内部改自己的版本表有风险，收益很低。）

Revision ID: 6aa5a53fd4f9
Revises: e13edaf3beb7
"""

from __future__ import annotations

from alembic import op

revision = "6aa5a53fd4f9"
down_revision = "e13edaf3beb7"
branch_labels = None
depends_on = None

COMMENT = "Alembic 迁移版本记账表（框架表，非业务）：每行一个已应用的迁移版本号，最新版本 = 当前 head"


def upgrade() -> None:
    op.execute(f"ALTER TABLE `alembic_version` COMMENT = '{COMMENT}'")


def downgrade() -> None:
    op.execute("ALTER TABLE `alembic_version` COMMENT = ''")
