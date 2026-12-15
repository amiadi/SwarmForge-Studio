"""swarm definitions get a version, and runs record which one they ran

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-14

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "swarm_definitions",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column("runs", sa.Column("swarm_version", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "swarm_version")
    op.drop_column("swarm_definitions", "version")
