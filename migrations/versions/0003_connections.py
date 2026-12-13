"""add connections table (Phase 4: integrations)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "connections",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("org_id", sa.String(length=255), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "github", "slack", "webhook_outbound", "webhook_inbound", name="connectionkind"
            ),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("encrypted_secret", sa.Text(), nullable=True),
        sa.Column("token_hash", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_connections_org_id", "connections", ["org_id"])
    op.create_index("ix_connections_token_hash", "connections", ["token_hash"])


def downgrade() -> None:
    op.drop_index("ix_connections_token_hash", table_name="connections")
    op.drop_index("ix_connections_org_id", table_name="connections")
    op.drop_table("connections")
    sa.Enum(name="connectionkind").drop(op.get_bind(), checkfirst=True)
