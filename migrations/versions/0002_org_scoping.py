"""add org_id for tenant isolation (Phase 3)

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13

No backfill: this app has no users yet, so there's no pre-Phase-3 data to
assign an org to. A deployment with real data would need a backfill step
before this can run as a NOT NULL add.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("swarm_definitions", sa.Column("org_id", sa.String(length=255), nullable=False))
    op.create_index("ix_swarm_definitions_org_id", "swarm_definitions", ["org_id"])
    op.drop_constraint("swarm_definitions_name_key", "swarm_definitions", type_="unique")
    op.create_unique_constraint(
        "uq_swarm_org_name", "swarm_definitions", ["org_id", "name"]
    )

    op.add_column("runs", sa.Column("org_id", sa.String(length=255), nullable=False))
    op.create_index("ix_runs_org_id", "runs", ["org_id"])


def downgrade() -> None:
    op.drop_index("ix_runs_org_id", table_name="runs")
    op.drop_column("runs", "org_id")

    op.drop_constraint("uq_swarm_org_name", "swarm_definitions", type_="unique")
    op.create_unique_constraint("swarm_definitions_name_key", "swarm_definitions", ["name"])
    op.drop_index("ix_swarm_definitions_org_id", table_name="swarm_definitions")
    op.drop_column("swarm_definitions", "org_id")
