"""collaboration tools: a service app's options, and each org's settings

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-21

`integration_apps.options` holds what a system admin chose for a
service's app beyond its id and secrets, such as which Atlassian products
(Confluence, Jira, Jira Service Management) its one sign-in asks for.

`org_collab_settings` holds an org admin's choices for the collaboration
tools their members connect: which tools members may use, and which
Atlassian sites (app/api/routers/org_collab.py). One row per org; the
settings are JSON so later tools add keys without a migration.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("integration_apps", sa.Column("options", sa.JSON(), nullable=True))
    op.create_table(
        "org_collab_settings",
        sa.Column("org_id", sa.String(255), primary_key=True),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("org_collab_settings")
    op.drop_column("integration_apps", "options")
