"""the system's address for connecting services, set from the admin area

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-20

Each service's redirect address, and where the browser may come back to
after someone connects an account, hang on the API's public address. It
used to come only from SWARMFORGE_PUBLIC_BASE_URL, which the installer
didn't set, so it stayed http://localhost:8000. The installer sets it
now, and a system admin can set it, and extra return addresses, on the
Integrations page (app/api/routers/admin_integrations.py). One row, id 1.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "integration_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("public_base_url", sa.String(500), nullable=True),
        sa.Column("return_origins", sa.JSON(), nullable=True),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("integration_settings")
