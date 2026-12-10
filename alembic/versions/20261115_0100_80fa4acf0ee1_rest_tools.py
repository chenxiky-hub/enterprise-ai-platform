"""Store a read-only HTTP tool definition on its connection."""

import sqlalchemy as sa
from alembic import op

revision = "80fa4acf0ee1"
down_revision = "2ed59841c2a0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cx_eap_mcp_servers", sa.Column("rest_tool", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("cx_eap_mcp_servers", "rest_tool")
