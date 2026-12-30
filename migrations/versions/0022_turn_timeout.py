"""each swarm sets how long one agent turn may take

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-29

A turn (all of an agent's model calls and tool calls in one step) used to
be cut off after five minutes, fixed in the code, which a slow local model
can need for a single answer. Existing swarms keep the five minutes.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | Sequence[str] | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "swarm_definitions",
        sa.Column("turn_timeout_seconds", sa.Integer(), nullable=False, server_default="300"),
    )


def downgrade() -> None:
    op.drop_column("swarm_definitions", "turn_timeout_seconds")
