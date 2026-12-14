"""add saved model credentials, and which one a run used

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-14

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "model_credentials",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("org_id", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.Enum("api_key", "local", name="modelcredentialkind"), nullable=False),
        sa.Column("provider", sa.String(length=100), nullable=True),
        sa.Column("api_base", sa.Text(), nullable=True),
        sa.Column("encrypted_secret", sa.Text(), nullable=True),
        sa.Column("secret_hint", sa.String(length=16), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "name", name="uq_model_credential_org_name"),
    )
    op.create_index("ix_model_credentials_org_id", "model_credentials", ["org_id"])
    op.add_column("runs", sa.Column("credential_id", sa.String(length=36), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "credential_id")
    op.drop_index("ix_model_credentials_org_id", table_name="model_credentials")
    op.drop_table("model_credentials")
    sa.Enum(name="modelcredentialkind").drop(op.get_bind(), checkfirst=True)
