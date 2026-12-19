"""run usage: each model call's tokens and estimated cost

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-19

The run page shows a run's tokens and cost, and an org's use can later be
counted from the same rows. Only numbers and names, no content
(app/durable/run_events.py writes them).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "run_usage",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(length=36),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("org_id", sa.String(length=255), nullable=False),
        sa.Column("agent", sa.String(length=200), nullable=True),
        sa.Column("step", sa.Integer(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("model", sa.String(length=200), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_run_usage_run_id", "run_usage", ["run_id"])
    op.create_index("ix_run_usage_org_id_created_at", "run_usage", ["org_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_run_usage_org_id_created_at", table_name="run_usage")
    op.drop_index("ix_run_usage_run_id", table_name="run_usage")
    op.drop_table("run_usage")
