"""Cost budget: department budget + money columns on quota alerts.

迭代 1「能算钱」的数据基础：
  * cx_eap_quota_rules.cost_limit    部门月度预算（元）。只告警不拦截——
    预算击穿时把整个部门停掉，是把成本问题升级成业务事故。
  * cx_eap_quota_alerts.used_cost / limit_cost  金额类告警的用量与上限快照。

token 额度与金额预算并存：token 是上游一定返回的事实（硬拦截用它），
金额是给人看的决策口径（预算告警用它）。

Revision ID: b7c1e5f2a8d3
Revises: a3b7c2d4e910
"""

import sqlalchemy as sa
from alembic import op

revision = "b7c1e5f2a8d3"
down_revision = "a3b7c2d4e910"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cx_eap_quota_rules",
        sa.Column(
            "cost_limit",
            sa.Float(),
            nullable=False,
            server_default="0",
            comment="本期金额上限（元）；0 表示不限制。部门预算用，只告警不拦截",
        ),
    )
    op.add_column(
        "cx_eap_quota_alerts",
        sa.Column(
            "used_cost",
            sa.Float(),
            nullable=False,
            server_default="0",
            comment="触发时已用金额（元）；金额类告警用",
        ),
    )
    op.add_column(
        "cx_eap_quota_alerts",
        sa.Column(
            "limit_cost",
            sa.Float(),
            nullable=False,
            server_default="0",
            comment="触发时金额上限快照（元）",
        ),
    )


def downgrade() -> None:
    op.drop_column("cx_eap_quota_alerts", "limit_cost")
    op.drop_column("cx_eap_quota_alerts", "used_cost")
    op.drop_column("cx_eap_quota_rules", "cost_limit")
