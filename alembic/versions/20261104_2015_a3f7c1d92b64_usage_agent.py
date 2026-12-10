"""llm_usage 增加 agent 列：把花费归因到"哪个 Agent"

Revision ID: a3f7c1d92b64
Revises: fe01219b4536
Create Date: 2026-11-04

为什么要这一列：
    在只有 entry（web_chat / task / node:xxx）的情况下，
    能回答"哪个入口花钱多"，但回答不了"哪个 Agent 花钱多、哪个 Agent 在重试烧钱"。
    Agent 观测的核心问题恰恰是后者。

历史数据：留空（当时没有这个信息，补算无依据）——与"历史不处理、新数据不允许缺"的口径一致。
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "a3f7c1d92b64"
down_revision = "fe01219b4536"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cx_eap_llm_usage",
        sa.Column("agent", sa.String(length=64), nullable=False, server_default="", comment="Agent 名称（历史数据为空）"),
    )
    op.create_index("ix_cx_eap_llm_usage_agent", "cx_eap_llm_usage", ["agent"])


def downgrade() -> None:
    op.drop_index("ix_cx_eap_llm_usage_agent", table_name="cx_eap_llm_usage")
    op.drop_column("cx_eap_llm_usage", "agent")
