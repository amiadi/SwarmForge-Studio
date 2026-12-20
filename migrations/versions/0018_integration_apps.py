"""system-wide integration apps, set from the admin area

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-20

The platform's own OAuth app for each service people connect (one Slack
app, one Atlassian app) used to come only from environment variables. A
system admin can now set it, or turn the service off for everyone, in
the admin area (app/api/routers/admin_integrations.py). A row here wins
over the environment; no row means the environment's values are used.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "integration_apps",
        sa.Column("provider", sa.String(50), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("client_id", sa.String(255), nullable=True),
        sa.Column("encrypted_secrets", sa.Text(), nullable=True),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("integration_apps")
