"""what the web interface needs: who started a run, a stopped run, and
the tool catalog workers publish

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-16

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # Outside the migration's transaction: Postgres won't use a new
        # enum value in the transaction that added it.
        with op.get_context().autocommit_block():
            op.execute("ALTER TYPE runstatus ADD VALUE IF NOT EXISTS 'cancelled'")
    op.add_column("runs", sa.Column("started_by", sa.String(255), nullable=True))
    op.add_column("runs", sa.Column("trigger", sa.String(40), nullable=True))
    op.create_index("ix_runs_org_id_created_at", "runs", ["org_id", "created_at"])
    op.create_table(
        "tool_catalog",
        sa.Column("name", sa.String(200), primary_key=True),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("permissions", sa.JSON(), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("tool_catalog")
    op.drop_index("ix_runs_org_id_created_at", table_name="runs")
    op.drop_column("runs", "trigger")
    op.drop_column("runs", "started_by")
    # Postgres can't drop an enum value; a stopped run reads as failed.
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "UPDATE runs SET status = 'failed', error = COALESCE(error, 'stopped') "
            "WHERE status = 'cancelled'"
        )
