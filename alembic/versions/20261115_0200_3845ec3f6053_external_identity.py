"""Add enterprise identity bindings and short-lived OAuth state."""

import sqlalchemy as sa
from alembic import op

revision = "3845ec3f6053"
down_revision = "80fa4acf0ee1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cx_eap_external_identities",
        sa.Column("id", sa.String(64), primary_key=True, comment="身份绑定键的 SHA-256 摘要"),
        sa.Column("provider", sa.String(16), nullable=False, server_default="", comment="身份来源"),
        sa.Column("app_id", sa.String(64), nullable=False, server_default="", comment="身份应用 ID"),
        sa.Column("tenant_key", sa.String(64), nullable=False, server_default="", comment="企业租户 ID"),
        sa.Column("subject", sa.String(128), nullable=False, server_default="", comment="应用内用户标识"),
        sa.Column(
            "user_id",
            sa.String(64),
            sa.ForeignKey("cx_eap_users.id", ondelete="CASCADE"),
            nullable=False,
            comment="平台用户 ID",
        ),
        comment="外部企业身份绑定",
    )
    op.create_index(
        "ix_cx_eap_external_identities_directory", "cx_eap_external_identities", ["provider", "app_id", "tenant_key"]
    )
    op.create_table(
        "cx_eap_external_login_challenges",
        sa.Column("id", sa.String(64), primary_key=True, comment="浏览器绑定凭据的 SHA-256 摘要"),
        sa.Column(
            "state_hash", sa.String(64), nullable=False, server_default="", comment="OAuth state 的 SHA-256 摘要"
        ),
        sa.Column("verifier", sa.String(128), nullable=False, server_default="", comment="PKCE verifier"),
        sa.Column("code", sa.String(512), nullable=False, server_default="", comment="待一次性兑换的授权码"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, comment="挑战有效期（UTC）"),
        comment="外部登录短期挑战",
    )
    op.create_index(
        "ix_cx_eap_external_login_challenges_expires_at", "cx_eap_external_login_challenges", ["expires_at"]
    )


def downgrade() -> None:
    op.drop_table("cx_eap_external_login_challenges")
    op.drop_table("cx_eap_external_identities")
