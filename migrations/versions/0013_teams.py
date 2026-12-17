"""teams, team members, resource grants, swarm access

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-18

Every swarm that already exists stays open to its whole org the way it
was before teams ("org" visibility, `org_level` "by_role": viewers see
it, editors change and run it). Only swarms made from now on start
private (app/api/access.py).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "teams",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(255), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "name", name="uq_team_org_name"),
    )
    op.create_index("ix_teams_org_id", "teams", ["org_id"])
    op.create_table(
        "team_members",
        sa.Column(
            "team_id",
            sa.String(36),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("user_id", sa.String(255), primary_key=True),
        sa.Column("maintainer", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("added_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_team_members_user_id", "team_members", ["user_id"])
    op.create_table(
        "resource_grants",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(255), nullable=False),
        sa.Column("resource_type", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.String(36), nullable=False),
        sa.Column("principal_type", sa.String(16), nullable=False),
        sa.Column("principal_id", sa.String(255), nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("granted_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "resource_type",
            "resource_id",
            "principal_type",
            "principal_id",
            name="uq_resource_grant_principal",
        ),
    )
    op.create_index(
        "ix_resource_grants_resource", "resource_grants", ["resource_type", "resource_id"]
    )
    op.create_index(
        "ix_resource_grants_principal",
        "resource_grants",
        ["org_id", "principal_type", "principal_id"],
    )
    with op.batch_alter_table("swarm_definitions") as batch:
        # Existing swarms keep working as before teams.
        batch.add_column(
            sa.Column("visibility", sa.String(16), nullable=False, server_default="org")
        )
        batch.add_column(
            sa.Column("org_level", sa.String(16), nullable=False, server_default="by_role")
        )
        batch.add_column(sa.Column("owner_team_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("sponsor_id", sa.String(255), nullable=True))
        batch.create_foreign_key(
            "fk_swarm_owner_team", "teams", ["owner_team_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    with op.batch_alter_table("swarm_definitions") as batch:
        batch.drop_constraint("fk_swarm_owner_team", type_="foreignkey")
        batch.drop_column("sponsor_id")
        batch.drop_column("owner_team_id")
        batch.drop_column("org_level")
        batch.drop_column("visibility")
    op.drop_index("ix_resource_grants_principal", table_name="resource_grants")
    op.drop_index("ix_resource_grants_resource", table_name="resource_grants")
    op.drop_table("resource_grants")
    op.drop_index("ix_team_members_user_id", table_name="team_members")
    op.drop_table("team_members")
    op.drop_index("ix_teams_org_id", table_name="teams")
    op.drop_table("teams")
