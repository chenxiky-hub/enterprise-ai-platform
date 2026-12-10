"""local user type and must change password

Revision ID: fd8eca17f29c
Revises: d70a2f699a61
Create Date: 2026-10-24 18:50:22.516408
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = 'fd8eca17f29c'
down_revision: str | None = 'd70a2f699a61'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cx_eap_users",
        sa.Column(
            "must_change_password",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
            comment="是否必须改密：管理员设初始口令后置 true，改密成功置 false",
        ),
    )
    # 放开第三种主体 local（本地账号：服务账号/测试号/没有钉钉的岗位）
    # Alembic 不会 autogenerate CHECK 的变更（MySQL），必须手写
    op.drop_constraint("ck_users_type_fields", "cx_eap_users", type_="check")
    op.create_check_constraint(
        "ck_users_type_fields",
        "cx_eap_users",
        "(user_type = 'dingtalk_employee' AND dingtalk_user_id IS NOT NULL) OR "
        "(user_type = 'external' AND company_name <> '') OR "
        "(user_type = 'local')",
    )


def downgrade() -> None:
    # 回退前必须先把 local 账号改型或删掉，否则约束加不上（这是有意的：不许静默丢数据）
    op.drop_constraint("ck_users_type_fields", "cx_eap_users", type_="check")
    op.create_check_constraint(
        "ck_users_type_fields",
        "cx_eap_users",
        "(user_type = 'dingtalk_employee' AND dingtalk_user_id IS NOT NULL) OR "
        "(user_type = 'external' AND company_name <> '')",
    )
    op.drop_column("cx_eap_users", "must_change_password")
