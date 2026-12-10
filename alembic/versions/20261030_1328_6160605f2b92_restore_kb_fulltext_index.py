"""restore kb fulltext index

Revision ID: 6160605f2b92
Revises: a45db0e53526
Create Date: 2026-10-30 13:28:58.865407
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '6160605f2b92'
down_revision: str | None = 'a45db0e53526'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """补回被 autogenerate 误删的中文全文索引。

    事故经过：加 restricted_roles 列时跑 `--autogenerate`，
    它发现库里有 ft_kb_chunk_text、模型里没有，于是生成了 drop_index，
    结果知识库检索直接报 1191（"Can't find FULLTEXT index"），
    而这个错误信息跟"索引被删"完全不像，排查绕了一圈。
    根治办法：模型里用 mysql_prefix/mysql_with_parser 显式声明该索引（已改）。
    """
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    exists = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() AND table_name = 'cx_eap_kb_chunks' "
            "AND index_name = 'ft_kb_chunk_text'"
        )
    ).scalar()
    if not exists:
        op.create_index(
            "ft_kb_chunk_text",
            "cx_eap_kb_chunks",
            ["text"],
            unique=False,
            mysql_prefix="FULLTEXT",
            mysql_with_parser="ngram",
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    op.execute("ALTER TABLE cx_eap_kb_chunks DROP INDEX ft_kb_chunk_text")
