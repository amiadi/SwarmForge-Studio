"""turn checkpoints: a turn's progress after each write to another service

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-19

A retried agent turn used to start over, so a mail or a Slack message it
had already sent went out again. Now the worker saves where the turn
stood after each such write, and a retry carries on from there
(app/durable/turn_journal.py).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "turn_checkpoints",
        sa.Column(
            "run_id",
            sa.String(length=36),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("step", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.String(length=255), nullable=False),
        sa.Column("agent", sa.String(length=200), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("in_doubt", sa.String(length=200), nullable=True),
        sa.Column("encrypted_state", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("turn_checkpoints")
