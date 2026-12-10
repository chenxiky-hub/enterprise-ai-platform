"""LLM prefix-cache tokens & cache price tier.

缓存命中率的三块数据基础（补 TD-013 的「缓存命中档无法表达」半边）：
  * cx_eap_model_prices.input_cache_per_mtok  缓存命中输入单价。0 = 未配置，
    计价时按输入单价兜底——不猜折扣，宁可账单偏高也不编一个假折扣。
  * cx_eap_llm_usage.cached_tokens            输入中命中上游前缀缓存的部分
    （prompt_tokens 的子集）。历史行为 0，命中率统计自动兼容。

Revision ID: c8d2f6a9b1e4
Revises: b7c1e5f2a8d3
"""

import sqlalchemy as sa
from alembic import op

revision = "c8d2f6a9b1e4"
down_revision = "b7c1e5f2a8d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cx_eap_model_prices",
        sa.Column(
            "input_cache_per_mtok",
            sa.Float(),
            nullable=False,
            server_default="0",
            comment="缓存命中输入单价：元/百万 token；0 = 未配置（按输入单价结算，不猜测折扣）",
        ),
    )
    op.add_column(
        "cx_eap_llm_usage",
        sa.Column(
            "cached_tokens",
            sa.Integer(),
            nullable=False,
            server_default="0",
            comment="输入中命中上游前缀缓存的部分（prompt_tokens 的子集）；历史行为 0，命中率按 0 计",
        ),
    )


def downgrade() -> None:
    op.drop_column("cx_eap_llm_usage", "cached_tokens")
    op.drop_column("cx_eap_model_prices", "input_cache_per_mtok")
