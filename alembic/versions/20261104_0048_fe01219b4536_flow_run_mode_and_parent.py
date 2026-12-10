"""flow_run_mode_and_parent

记录"这次运行是什么性质"：完整运行 / 从失败处重跑 / 单节点试跑，
以及重跑自哪一次运行（parent_run_id）。

为什么审计需要它：
    同一个运行列表里混着三种语义不同的执行。若不分清，
    统计"失败率"时会把单节点试跑的失败也算进整条流程，判断就偏了。

Revision ID: fe01219b4536
Revises: baf107715f1b
Create Date: 2026-11-04 00:48:31
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "fe01219b4536"
down_revision: str | None = "baf107715f1b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cx_eap_flow_runs",
        sa.Column("mode", sa.String(16), nullable=False, server_default="run", comment="run/rerun/node_test"),
    )
    op.add_column(
        "cx_eap_flow_runs",
        sa.Column("parent_run_id", sa.String(64), nullable=False, server_default="", comment="重跑来源"),
    )


def downgrade() -> None:
    op.drop_column("cx_eap_flow_runs", "parent_run_id")
    op.drop_column("cx_eap_flow_runs", "mode")
