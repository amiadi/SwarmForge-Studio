"""home page "needs you" list: items a person cleared

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-19

The home page lists what needs the person (app/api/attention.py): failed
runs, paused or failing schedules, API keys about to expire, swarms with
no sponsor. Clearing one is per person and space.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "attention_dismissals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(255), nullable=False),
        sa.Column("user_id", sa.String(255), nullable=False),
        sa.Column("item_key", sa.String(200), nullable=False),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "user_id", "item_key", name="uq_attention_dismissal"),
    )


def downgrade() -> None:
    op.drop_table("attention_dismissals")
