"""llm_usage: agent_version + error_class columns.

对照 HLD 不变量 1（每次调用带 agent_version）与 3.5（首因分类）：
  * agent_version  Agent 版本号，历史行补 0（0=非 Agent 调用或未发布）
  * error_class    首因分类，历史错误行补 other（聚类口径统一）

阶段一收尾：有了这两列，任取一条调用能答出六问
（谁/应用/版本/多久/多少钱/成没成）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d9f4a2c8e617"
down_revision: str | None = "c5d7e9a1b3f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cx_eap_llm_usage",
        sa.Column(
            "agent_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
            comment="Agent 版本号（agent_versions.version_no；0=非 Agent 调用或未发布）",
        ),
    )
    op.add_column(
        "cx_eap_llm_usage",
        sa.Column(
            "error_class",
            sa.String(length=32),
            nullable=False,
            server_default="",
            comment="首因分类（HLD 3.5）：upstream_5xx/timeout/quota_exceeded 等，异常自动聚类用",
        ),
    )
    # 存量错误行统一归 other：宁可粗，也不要一半行没标签
    op.execute("UPDATE cx_eap_llm_usage SET error_class='other' WHERE status='error' AND error_code<>''")


def downgrade() -> None:
    op.drop_column("cx_eap_llm_usage", "error_class")
    op.drop_column("cx_eap_llm_usage", "agent_version")
