"""Group MCP connections by business system and select published tools."""

import sqlalchemy as sa
from alembic import op

revision = "2ed59841c2a0"
down_revision = "a3f7c1d92b64"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cx_eap_mcp_systems",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("display_name", sa.String(96), nullable=False),
        sa.Column("environment", sa.String(32), nullable=False, server_default=""),
        sa.Column("owner", sa.String(64), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    with op.batch_alter_table("cx_eap_mcp_servers") as batch:
        batch.add_column(sa.Column("system_name", sa.String(64)))
        batch.add_column(sa.Column("published_tools", sa.JSON()))
        batch.add_column(sa.Column("endpoint_url", sa.String(255)))
        batch.create_index("ix_cx_eap_mcp_servers_system_name", ["system_name"])
        batch.create_foreign_key(
            "fk_cx_eap_mcp_servers_system_name_cx_eap_mcp_systems",
            "cx_eap_mcp_systems",
            ["system_name"],
            ["name"],
        )


def downgrade() -> None:
    with op.batch_alter_table("cx_eap_mcp_servers") as batch:
        batch.drop_constraint("fk_cx_eap_mcp_servers_system_name_cx_eap_mcp_systems", type_="foreignkey")
        batch.drop_index("ix_cx_eap_mcp_servers_system_name")
        batch.drop_column("published_tools")
        batch.drop_column("endpoint_url")
        batch.drop_column("system_name")
    op.drop_table("cx_eap_mcp_systems")
