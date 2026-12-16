"""scheduled runs: a swarm that runs by itself at set times

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-16

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "schedules",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(255), nullable=False),
        sa.Column(
            "swarm_id",
            sa.String(36),
            sa.ForeignKey("swarm_definitions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("credential_id", sa.String(36), nullable=True),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("last_run_id", sa.String(36), nullable=True),
        sa.Column("last_fired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_schedules_org_id", "schedules", ["org_id"])
    op.create_index("ix_schedules_swarm_id", "schedules", ["swarm_id"])
    op.add_column("runs", sa.Column("schedule_id", sa.String(36), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "schedule_id")
    op.drop_index("ix_schedules_swarm_id", table_name="schedules")
    op.drop_index("ix_schedules_org_id", table_name="schedules")
    op.drop_table("schedules")
