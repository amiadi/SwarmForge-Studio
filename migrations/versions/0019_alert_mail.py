"""alert email that SwarmForge sends itself

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-20

Grafana can't change its own mail server without a restart, so the
admin area lets SwarmForge email alerts: Grafana hands each alert to
the API (POST /v1/alerts/grafana), which sends it through the system
mail server (app/api/alert_mail.py). One row holds that server with its
password and the token Grafana proves itself with, both encrypted, and
the recipients.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "alert_mail",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("encrypted_smtp", sa.Text(), nullable=True),
        sa.Column("encrypted_token", sa.Text(), nullable=True),
        sa.Column("recipients", sa.JSON(), nullable=False),
        sa.Column("integration_uid", sa.String(100), nullable=True),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("alert_mail")
